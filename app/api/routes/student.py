from collections import defaultdict
from datetime import datetime, timedelta, timezone
import random
from typing import Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_student
from app.core.security import hash_password, verify_password
from app.db.session import get_db
from app.models.entities import (
    CodingPracticeProgress,
    ObjectivePracticeProgress,
    PracticeTopicOrder,
    Question,
    QuestionBankItem,
    Quiz,
    QuizAssignment,
    QuizAttempt,
    User,
    ViolationLog,
)
from app.schemas.student import (
    CheckAnswerRequest,
    CheckAnswerResponse,
    CodingPracticeDetailOut,
    CodingPracticeListResponse,
    CodingPracticeProgressOut,
    CodingPracticeQuestionSummaryOut,
    CodingPracticeSaveRequest,
    CodingPracticeStatusRequest,
    CodingPracticeSubmitRequest,
    CodingPracticeTopicStatsOut,
    McqPracticeCheckRequest,
    McqPracticeCheckResponse,
    McqPracticeListResponse,
    McqPracticeQuestionOut,
    McqPracticeStatusRequest,
    McqPracticeSubjectStatsOut,
    RecordViolationRequest,
    RecordViolationResponse,
    SaveDraftAnswerRequest,
    StartAttemptResponse,
    StudentAllResultsAttemptOut,
    StudentAllResultsResponse,
    StudentAssignmentOut,
    StudentAttemptResultOut,
    StudentAttemptSummaryOut,
    StudentLeaderboardEntryOut,
    StudentLeaderboardResponse,
    StudentPracticeSubmissionDetailOut,
    StudentProfileHeatmapDayOut,
    StudentProfileResponse,
    StudentProfileUpdateRequest,
    StudentQuestionTypeBreakdownOut,
    SubmitAttemptRequest,
    TimerPauseRequest,
    TimerPauseResponse,
)
from app.services.grading import build_student_question_view, grade_attempt, grade_question
from app.services.sections import allocate_section_questions

router = APIRouter(prefix="/student", tags=["Student"])


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _merge_locked_draft_answers(attempt: QuizAttempt, incoming_answers: Dict) -> Dict:
    """Prevent locked answers from being overwritten when show_answer mode is active."""
    merged = dict(incoming_answers or {})
    if attempt.quiz.show_answer:
        locked = attempt.locked_answers or {}
        existing_draft = attempt.draft_answers or {}
        for qid_str, lock_info in locked.items():
            if qid_str not in existing_draft:
                continue
            if isinstance(lock_info, dict) and lock_info.get("partial"):
                existing_matches = dict((existing_draft.get(qid_str) or {}).get("matches") or {})
                incoming_matches = dict((merged.get(qid_str) or {}).get("matches") or {})
                for k, v in existing_matches.items():
                    if v:
                        incoming_matches[k] = v
                merged[qid_str] = {"matches": incoming_matches}
            else:
                merged[qid_str] = existing_draft[qid_str]
    return merged


def _get_attempt_expires_at(attempt: QuizAttempt, now: Optional[datetime] = None) -> datetime:
    """Compute effective expiration timestamp accounting for accumulated + active evaluation pauses."""
    ref_now = now or datetime.now(timezone.utc)
    started = _ensure_utc(attempt.started_at)
    extra_seconds = int(getattr(attempt, "paused_seconds", 0) or 0)
    paused_at = _ensure_utc(getattr(attempt, "timer_paused_at", None))
    if paused_at is not None:
        extra_seconds += max(0, int((ref_now - paused_at).total_seconds()))
    return started + timedelta(minutes=attempt.quiz.duration_minutes) + timedelta(seconds=extra_seconds)


def _flush_active_pause(attempt: QuizAttempt, now: Optional[datetime] = None) -> bool:
    """Fold an open evaluation pause into paused_seconds and clear timer_paused_at."""
    paused_at = _ensure_utc(getattr(attempt, "timer_paused_at", None))
    if paused_at is None:
        return False
    ref_now = now or datetime.now(timezone.utc)
    elapsed = max(0, int((ref_now - paused_at).total_seconds()))
    attempt.paused_seconds = int(getattr(attempt, "paused_seconds", 0) or 0) + elapsed
    attempt.timer_paused_at = None
    return True


def _finalize_attempt(
    db: Session,
    attempt: QuizAttempt,
    answers: Dict,
    final_status: str,
) -> QuizAttempt:
    quiz = attempt.quiz
    effective_answers = _merge_locked_draft_answers(attempt, answers)
    q_map = {q.id: q for q in quiz.questions}
    if attempt.question_order:
        served_questions = [q_map[qid] for qid in attempt.question_order if qid in q_map]
    else:
        served_questions = sorted(quiz.questions, key=lambda x: x.order_index)

    score, max_score, percentage, passed, details = grade_attempt(
        questions=served_questions,
        answers=effective_answers,
        passing_percentage=quiz.passing_percentage,
    )
    now = datetime.now(timezone.utc)
    _flush_active_pause(attempt, now)
    attempt.draft_answers = effective_answers
    attempt.score = score
    attempt.max_score = max_score
    attempt.percentage = percentage
    attempt.passed = passed
    attempt.graded_details = details
    attempt.status = final_status
    attempt.submitted_at = now

    assignment = attempt.assignment
    assignment.status = "terminated" if final_status == "terminated_malpractice" else "completed"

    db.commit()
    db.refresh(attempt)
    return attempt


def _check_and_handle_timeout(db: Session, attempt: QuizAttempt) -> bool:
    if attempt.status != "in_progress":
        return False
    now = datetime.now(timezone.utc)
    expires_at = _get_attempt_expires_at(attempt, now)
    if now >= expires_at:
        _finalize_attempt(db, attempt, attempt.draft_answers or {}, "timed_out")
        return True
    return False


def _serialize_assignment_out(a: QuizAssignment, db: Session) -> StudentAssignmentOut:
    now = datetime.now(timezone.utc)
    attempts = sorted(a.attempts or [], key=lambda att: att.attempt_number)
    for att in attempts:
        if att.status == "in_progress":
            _check_and_handle_timeout(db, att)

    quiz = a.quiz
    questions = quiz.questions or []
    pool_count = len(questions)
    effective_count = (
        min(quiz.questions_to_ask, pool_count) if quiz.questions_to_ask else pool_count
    )
    max_attempts = quiz.max_attempts or 1
    in_progress_att = next((att for att in attempts if att.status == "in_progress"), None)
    finished_atts = [att for att in attempts if att.status != "in_progress"]
    attempts_used = len(finished_atts)
    latest_att = in_progress_att or (finished_atts[-1] if finished_atts else None)

    due_at = _ensure_utc(a.due_at)
    past_due = bool(due_at and now > due_at)
    can_start_new = bool(
        in_progress_att is not None or (attempts_used < max_attempts and not past_due)
    )

    history = [
        StudentAttemptSummaryOut(
            attempt_id=att.id,
            attempt_number=att.attempt_number,
            status=att.status,
            score=att.score,
            max_score=att.max_score,
            percentage=att.percentage,
            passed=att.passed,
            violation_count=att.violation_count,
            started_at=_ensure_utc(att.started_at),
            submitted_at=_ensure_utc(att.submitted_at),
        )
        for att in reversed(finished_atts)
    ]

    return StudentAssignmentOut(
        assignment_id=a.id,
        quiz_id=quiz.id,
        quiz_title=quiz.title,
        quiz_description=quiz.description,
        duration_minutes=quiz.duration_minutes,
        passing_percentage=quiz.passing_percentage,
        max_violations=quiz.max_violations,
        show_answer=bool(quiz.show_answer),
        is_course_quiz=bool(getattr(quiz, "is_course_quiz", False)),
        question_count=pool_count,
        questions_to_ask=quiz.questions_to_ask,
        effective_question_count=effective_count,
        max_attempts=max_attempts,
        attempts_used=attempts_used,
        can_start_new_attempt=can_start_new,
        has_in_progress_attempt=in_progress_att is not None,
        total_marks=round(sum(float(q.marks) for q in questions), 2),
        status=a.status,
        due_at=due_at,
        assigned_at=_ensure_utc(a.assigned_at),
        attempt_id=latest_att.id if latest_att else None,
        attempt_number=latest_att.attempt_number if latest_att else None,
        attempt_status=latest_att.status if latest_att else None,
        score=latest_att.score if latest_att else None,
        max_score=latest_att.max_score if latest_att else None,
        percentage=latest_att.percentage if latest_att else None,
        passed=latest_att.passed if latest_att else None,
        violation_count=latest_att.violation_count if latest_att else 0,
        submitted_at=_ensure_utc(latest_att.submitted_at) if latest_att else None,
        attempt_history=history,
    )


@router.get("/assignments", response_model=List[StudentAssignmentOut])
def list_my_assignments(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    assignments = (
        db.query(QuizAssignment)
        .join(Quiz, QuizAssignment.quiz_id == Quiz.id)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
        )
        .filter(
            QuizAssignment.student_id == student.id,
            Quiz.is_course_quiz == False,  # noqa: E712
        )
        .order_by(QuizAssignment.assigned_at.desc())
        .all()
    )
    return [_serialize_assignment_out(a, db) for a in assignments]


@router.get("/assignments/{assignment_id}", response_model=StudentAssignmentOut)
def get_my_assignment_detail(
    assignment_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    assignment = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
        )
        .filter(
            QuizAssignment.id == assignment_id,
            QuizAssignment.student_id == student.id,
        )
        .first()
    )
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Allotted quiz not found.")
    return _serialize_assignment_out(assignment, db)


@router.get("/results", response_model=StudentAllResultsResponse)
def get_my_all_results(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempts = (
        db.query(QuizAttempt)
        .options(selectinload(QuizAttempt.quiz).selectinload(Quiz.questions))
        .filter(QuizAttempt.student_id == student.id)
        .order_by(QuizAttempt.started_at.desc())
        .all()
    )

    for att in attempts:
        if att.status == "in_progress":
            _check_and_handle_timeout(db, att)

    finished = [att for att in attempts if att.status != "in_progress"]
    finished.sort(
        key=lambda att: _ensure_utc(att.submitted_at) or _ensure_utc(att.started_at),
        reverse=True,
    )

    type_acc: dict[str, dict] = defaultdict(
        lambda: {"total_questions": 0, "correct_count": 0, "earned_marks": 0.0, "max_marks": 0.0}
    )

    attempt_rows: List[StudentAllResultsAttemptOut] = []
    percentages: List[float] = []
    passed_count = 0
    total_violations = 0
    clean_attempts = 0
    distinct_quizzes = set()

    for att in finished:
        distinct_quizzes.add(att.quiz_id)
        pct = float(att.percentage or 0.0)
        percentages.append(pct)
        if att.passed:
            passed_count += 1
        total_violations += att.violation_count or 0
        if (att.violation_count or 0) == 0:
            clean_attempts += 1

        details = att.graded_details or []
        correct_in_att = 0
        for d in details:
            q_type = d.get("question_type", "unknown")
            type_acc[q_type]["total_questions"] += 1
            if d.get("is_correct"):
                correct_in_att += 1
                type_acc[q_type]["correct_count"] += 1
            type_acc[q_type]["earned_marks"] += float(d.get("earned_marks") or 0.0)
            type_acc[q_type]["max_marks"] += float(d.get("max_marks") or 0.0)

        started = _ensure_utc(att.started_at)
        submitted = _ensure_utc(att.submitted_at) or started
        duration_seconds = max(0, int((submitted - started).total_seconds()))

        attempt_rows.append(
            StudentAllResultsAttemptOut(
                attempt_id=att.id,
                assignment_id=att.assignment_id,
                quiz_id=att.quiz_id,
                quiz_title=att.quiz.title,
                attempt_number=att.attempt_number or 1,
                max_attempts=att.quiz.max_attempts or 1,
                status=att.status,
                score=float(att.score or 0.0),
                max_score=float(att.max_score or 0.0),
                percentage=pct,
                passed=bool(att.passed),
                violation_count=att.violation_count or 0,
                max_violations=att.quiz.max_violations,
                correct_count=correct_in_att,
                total_questions=len(details),
                duration_seconds=duration_seconds,
                started_at=started,
                submitted_at=submitted,
            )
        )

    total_finished = len(finished)
    by_type = [
        StudentQuestionTypeBreakdownOut(
            question_type=q_type,
            total_questions=stat["total_questions"],
            correct_count=stat["correct_count"],
            earned_marks=round(stat["earned_marks"], 2),
            max_marks=round(stat["max_marks"], 2),
            accuracy_percentage=(
                round((stat["earned_marks"] / stat["max_marks"]) * 100, 1)
                if stat["max_marks"] > 0
                else 0.0
            ),
        )
        for q_type, stat in type_acc.items()
    ]

    summary = {
        "total_quizzes_attended": len(distinct_quizzes),
        "total_attempts": total_finished,
        "average_percentage": round(sum(percentages) / total_finished, 2) if total_finished else None,
        "highest_percentage": max(percentages) if percentages else None,
        "lowest_percentage": min(percentages) if percentages else None,
        "passed_count": passed_count,
        "failed_count": total_finished - passed_count,
        "pass_rate": round((passed_count / total_finished) * 100, 1) if total_finished else None,
        "total_violations": total_violations,
        "clean_attempts": clean_attempts,
    }

    return StudentAllResultsResponse(
        summary=summary,
        by_question_type=by_type,
        attempts=attempt_rows,
    )


@router.post("/assignments/{assignment_id}/start", response_model=StartAttemptResponse)
def start_or_resume_attempt(
    assignment_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    assignment = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts),
        )
        .filter(
            QuizAssignment.id == assignment_id,
            QuizAssignment.student_id == student.id,
        )
        .first()
    )
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assigned quiz not found.")

    quiz = assignment.quiz
    if not quiz.questions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This quiz has no questions.",
        )

    attempts = sorted(assignment.attempts or [], key=lambda att: att.attempt_number)
    for att in attempts:
        if att.status == "in_progress":
            _check_and_handle_timeout(db, att)

    in_progress = next((att for att in attempts if att.status == "in_progress"), None)
    max_attempts = quiz.max_attempts or 1

    if in_progress is not None:
        attempt = in_progress
    else:
        finished_count = sum(1 for att in attempts if att.status != "in_progress")
        if finished_count >= max_attempts:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Maximum attempts ({max_attempts}) reached for this quiz.",
            )

        due_at = _ensure_utc(assignment.due_at)
        if due_at and datetime.now(timezone.utc) > due_at:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="The due date for this quiz has passed.",
            )

        # On 2nd+ attempts, exclude questions already answered 100% correctly in previous attempts;
        # failed or unanswered questions remain eligible to repeat.
        correctly_answered_ids: Set[int] = set()
        if finished_count > 0:
            for prev_att in attempts:
                if prev_att.status == "in_progress":
                    continue
                for detail in (prev_att.graded_details or []):
                    if (
                        isinstance(detail, dict)
                        and detail.get("is_correct") is True
                        and detail.get("question_id") is not None
                    ):
                        correctly_answered_ids.add(int(detail["question_id"]))

        pool = sorted(quiz.questions, key=lambda x: x.order_index)
        raw_sections = [s for s in (quiz.sections or []) if isinstance(s, dict) and s.get("id")]
        section_map: Dict[str, str] = {}
        if raw_sections:
            selected_questions, section_map = allocate_section_questions(
                raw_sections,
                pool,
                shuffle_within=bool(quiz.shuffle_questions),
                multi_attempt_random=(max_attempts > 1),
                excluded_ids=correctly_answered_ids,
            )
            if not selected_questions and correctly_answered_ids:
                # Fallback only if student has already mastered 100% of every question across all sections
                selected_questions, section_map = allocate_section_questions(
                    raw_sections,
                    pool,
                    shuffle_within=bool(quiz.shuffle_questions),
                    multi_attempt_random=(max_attempts > 1),
                )
        else:
            candidate_pool = (
                [q for q in pool if q.id not in correctly_answered_ids]
                if correctly_answered_ids
                else pool
            )
            if not candidate_pool:
                candidate_pool = pool
            target_count = (
                min(quiz.questions_to_ask, len(candidate_pool))
                if quiz.questions_to_ask
                else len(candidate_pool)
            )
            if quiz.questions_to_ask or quiz.shuffle_questions or max_attempts > 1:
                selected_questions = random.sample(candidate_pool, target_count)
            else:
                selected_questions = candidate_pool[:target_count]

        q_ids = [q.id for q in selected_questions]

        match_shuffles: Dict[str, List[str]] = {}
        for q in selected_questions:
            if q.question_type == "match":
                rights = [p["right"] for p in (q.payload or {}).get("pairs", [])]
                random.shuffle(rights)
                match_shuffles[str(q.id)] = rights

        max_score = round(sum(float(q.marks) for q in selected_questions), 2)
        attempt = QuizAttempt(
            assignment_id=assignment.id,
            attempt_number=finished_count + 1,
            quiz_id=quiz.id,
            student_id=student.id,
            status="in_progress",
            started_at=datetime.now(timezone.utc),
            draft_answers={},
            locked_answers={},
            match_shuffles=match_shuffles,
            question_order=q_ids,
            section_map=section_map,
            max_score=max_score,
            violation_count=0,
        )
        assignment.status = "in_progress"
        db.add(attempt)
        db.commit()
        db.refresh(attempt)

    now = datetime.now(timezone.utc)
    if _flush_active_pause(attempt, now):
        db.commit()
        db.refresh(attempt)
    started_at = _ensure_utc(attempt.started_at)
    expires_at = _get_attempt_expires_at(attempt, now)
    remaining_seconds = max(0, int((expires_at - now).total_seconds()))

    q_map = {q.id: q for q in quiz.questions}
    ordered_ids = attempt.question_order or [q.id for q in sorted(quiz.questions, key=lambda x: x.order_index)]
    attempt_section_map = attempt.section_map or {}
    questions_view = [
        build_student_question_view(
            q_map[qid],
            shuffled_right=(attempt.match_shuffles or {}).get(str(qid)),
            section_id_override=attempt_section_map.get(str(qid)),
            include_instant_key=bool(quiz.show_answer),
        )
        for qid in ordered_ids
        if qid in q_map
    ]

    return StartAttemptResponse(
        attempt_id=attempt.id,
        attempt_number=attempt.attempt_number or 1,
        max_attempts=max_attempts,
        assignment_id=assignment.id,
        quiz_id=quiz.id,
        quiz_title=quiz.title,
        quiz_description=quiz.description,
        duration_minutes=quiz.duration_minutes,
        passing_percentage=quiz.passing_percentage,
        max_violations=quiz.max_violations,
        show_answer=bool(quiz.show_answer),
        is_course_quiz=bool(getattr(quiz, "is_course_quiz", False)),
        violation_count=attempt.violation_count,
        status=attempt.status,
        started_at=started_at,
        expires_at=expires_at,
        remaining_seconds=remaining_seconds,
        sections=[s for s in (quiz.sections or []) if isinstance(s, dict)],
        questions=questions_view,
        draft_answers=attempt.draft_answers or {},
        revealed_answers=(attempt.locked_answers or {}) if quiz.show_answer else {},
    )


def _get_active_student_attempt(
    db: Session,
    attempt_id: int,
    student_id: int,
    load_questions: bool = True,
) -> QuizAttempt:
    quiz_loader = (
        selectinload(QuizAttempt.quiz).selectinload(Quiz.questions)
        if load_questions
        else selectinload(QuizAttempt.quiz)
    )
    attempt = (
        db.query(QuizAttempt)
        .options(
            quiz_loader,
            selectinload(QuizAttempt.assignment),
        )
        .filter(QuizAttempt.id == attempt_id, QuizAttempt.student_id == student_id)
        .first()
    )
    if not attempt:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found.")
    return attempt


@router.patch("/attempts/{attempt_id}/answers")
def save_draft_answers(
    attempt_id: int,
    payload: SaveDraftAnswerRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id, load_questions=False)
    if _check_and_handle_timeout(db, attempt):
        return {"status": attempt.status, "saved": False, "timed_out": True}
    if attempt.status != "in_progress":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Attempt is already closed.")

    attempt.draft_answers = _merge_locked_draft_answers(attempt, payload.answers)
    db.commit()
    return {"status": attempt.status, "saved": True, "timed_out": False}


@router.post("/attempts/{attempt_id}/timer-pause", response_model=TimerPauseResponse)
def set_attempt_timer_pause(
    attempt_id: int,
    payload: TimerPauseRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id, load_questions=False)
    if _check_and_handle_timeout(db, attempt):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Attempt time has expired.")
    if attempt.status != "in_progress":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Attempt is already closed.")

    now = datetime.now(timezone.utc)
    if payload.paused:
        if attempt.timer_paused_at is None:
            attempt.timer_paused_at = now
            db.commit()
            db.refresh(attempt)
    else:
        if _flush_active_pause(attempt, now):
            db.commit()
            db.refresh(attempt)

    expires_at = _get_attempt_expires_at(attempt, now)
    remaining_seconds = max(0, int((expires_at - now).total_seconds()))
    return TimerPauseResponse(
        paused=attempt.timer_paused_at is not None,
        paused_seconds=int(attempt.paused_seconds or 0),
        expires_at=expires_at,
        remaining_seconds=remaining_seconds,
    )


@router.post("/attempts/{attempt_id}/check-answer", response_model=CheckAnswerResponse)
def check_and_lock_answer(
    attempt_id: int,
    payload: CheckAnswerRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id, load_questions=False)
    if _check_and_handle_timeout(db, attempt):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Attempt time has expired.")
    if attempt.status != "in_progress":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Attempt is already closed.")
    if not attempt.quiz.show_answer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Instant answer reveal is not enabled for this quiz.",
        )

    qid_str = str(payload.question_id)
    if attempt.question_order and payload.question_id not in attempt.question_order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not part of this attempt.")

    question = (
        db.query(Question)
        .filter(Question.id == payload.question_id, Question.quiz_id == attempt.quiz_id)
        .first()
    )
    if not question:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")

    locked_map = dict(attempt.locked_answers or {})
    existing = locked_map.get(qid_str)
    if existing and not (question.question_type == "match" and existing.get("partial")):
        return CheckAnswerResponse(
            **{k: v for k, v in existing.items() if k != "partial"},
            locked=True,
            already_locked=True,
            partial=False,
        )

    effective_answer = payload.answer
    is_partial = False
    if question.question_type == "match":
        pairs = (question.payload or {}).get("pairs", [])
        incoming_matches = dict((payload.answer or {}).get("matches") or {}) if isinstance(payload.answer, dict) else {}
        existing_matches = dict(((attempt.draft_answers or {}).get(qid_str) or {}).get("matches") or {})
        merged_matches = dict(incoming_matches)
        # Preserve any pair choices that were already revealed/locked on earlier row selections
        if existing and existing.get("partial"):
            for k, v in existing_matches.items():
                if v:
                    merged_matches[k] = v
        effective_answer = {"matches": merged_matches}
        all_filled = len(pairs) > 0 and all(
            bool(merged_matches.get(str(idx))) for idx in range(len(pairs))
        )
        is_partial = bool(payload.partial) and not all_filled

    graded = grade_question(question, effective_answer)
    correct_opt_idx = (
        (question.payload or {}).get("correct_option_index")
        if question.question_type == "mcq"
        else None
    )
    correct_answer_value = graded["correct_answer"]
    if question.question_type in {"coding", "sql"}:
        # Never expose full Java/SQL solution code during instant check; return only failing testcase info.
        raw_results = (
            effective_answer.get("test_results")
            if isinstance(effective_answer, dict)
            else None
        ) or []
        input_cases = (question.payload or {}).get("input_testcases", [])
        failing_cases = []
        for idx, tc in enumerate(input_cases):
            res_item = raw_results[idx] if idx < len(raw_results) and isinstance(raw_results[idx], dict) else {}
            if res_item.get("passed") is True:
                continue
            failing_cases.append({
                "index": idx + 1,
                "label": tc.get("label") or f"Test Case {idx + 1}",
                "is_sample": bool(tc.get("is_sample", idx < 2)),
                "status": res_item.get("status") or ("Not Passing" if raw_results else "Not Evaluated"),
                "input": tc.get("seed_sql") or tc.get("seedSql") if question.question_type == "sql" else tc.get("input"),
                "expected": res_item.get("expectedDisplay") if res_item.get("expectedDisplay") is not None else tc.get("expected"),
                "actual": res_item.get("actualDisplay"),
            })
        correct_answer_value = {"failing_testcases": failing_cases}

    reveal_record = {
        "question_id": question.id,
        "is_correct": graded["is_correct"],
        "earned_marks": graded["earned_marks"],
        "max_marks": graded["max_marks"],
        "student_answer": graded["student_answer"],
        "correct_answer": correct_answer_value,
        "correct_option_index": correct_opt_idx,
        "explanation": graded.get("explanation"),
        "partial": is_partial,
    }

    never_lock_type = question.question_type in {"coding", "sql"}
    should_lock = not is_partial and not never_lock_type

    if should_lock:
        locked_map[qid_str] = reveal_record
        attempt.locked_answers = locked_map
    draft_map = dict(attempt.draft_answers or {})
    draft_map[qid_str] = effective_answer
    attempt.draft_answers = draft_map
    db.commit()

    return CheckAnswerResponse(
        **{k: v for k, v in reveal_record.items() if k != "partial"},
        locked=should_lock,
        already_locked=False,
        partial=is_partial,
    )


@router.post("/attempts/{attempt_id}/violation", response_model=RecordViolationResponse)
def record_violation(
    attempt_id: int,
    payload: RecordViolationRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id)
    if _check_and_handle_timeout(db, attempt) or attempt.status != "in_progress":
        return RecordViolationResponse(
            attempt_id=attempt.id,
            violation_count=attempt.violation_count,
            max_violations=attempt.quiz.max_violations,
            auto_submitted=True,
            status=attempt.status,
            message="Attempt is already closed.",
        )

    log = ViolationLog(
        attempt_id=attempt.id,
        violation_type=payload.violation_type.strip(),
        details=payload.details,
    )
    db.add(log)
    attempt.violation_count += 1
    max_v = attempt.quiz.max_violations

    if attempt.violation_count >= max_v:
        db.flush()
        _finalize_attempt(
            db,
            attempt,
            attempt.draft_answers or {},
            "terminated_malpractice",
        )
        return RecordViolationResponse(
            attempt_id=attempt.id,
            violation_count=attempt.violation_count,
            max_violations=max_v,
            auto_submitted=True,
            status=attempt.status,
            message="Maximum malpractice warnings exceeded. Quiz has been automatically submitted.",
        )

    db.commit()
    remaining = max_v - attempt.violation_count
    return RecordViolationResponse(
        attempt_id=attempt.id,
        violation_count=attempt.violation_count,
        max_violations=max_v,
        auto_submitted=False,
        status=attempt.status,
        message=f"Malpractice warning {attempt.violation_count} of {max_v} recorded. {remaining} warning(s) remaining before automatic submission.",
    )


@router.post("/attempts/{attempt_id}/submit", response_model=StudentAttemptResultOut)
def submit_attempt(
    attempt_id: int,
    payload: SubmitAttemptRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id)

    if attempt.status == "in_progress":
        now = datetime.now(timezone.utc)
        expires_at = _get_attempt_expires_at(attempt, now)
        is_timed_out = now > (expires_at + timedelta(seconds=10))
        final_status = "timed_out" if is_timed_out else "submitted"
        _finalize_attempt(db, attempt, payload.answers, final_status)

    return StudentAttemptResultOut(
        attempt_id=attempt.id,
        attempt_number=attempt.attempt_number or 1,
        max_attempts=attempt.quiz.max_attempts or 1,
        quiz_id=attempt.quiz_id,
        quiz_title=attempt.quiz.title,
        status=attempt.status,
        score=attempt.score or 0.0,
        max_score=attempt.max_score,
        percentage=attempt.percentage or 0.0,
        passed=bool(attempt.passed),
        violation_count=attempt.violation_count,
        max_violations=attempt.quiz.max_violations,
        started_at=_ensure_utc(attempt.started_at),
        submitted_at=_ensure_utc(attempt.submitted_at),
        graded_details=attempt.graded_details or [],
    )


_DIFFICULTY_MINUTES = {"Easy": 10, "Medium": 20, "Hard": 50}
_DIFFICULTY_RANK = {"Easy": 0, "Medium": 1, "Hard": 2}


def _load_practice_topic_rank_map(
    db: Session, allowed_types: List[str]
) -> Dict[Tuple[str, str], int]:
    rows = (
        db.query(PracticeTopicOrder)
        .filter(PracticeTopicOrder.question_type.in_(allowed_types))
        .order_by(PracticeTopicOrder.order_index.asc(), PracticeTopicOrder.id.asc())
        .all()
    )
    return {
        (row.question_type.lower(), row.topic_key.lower()): int(row.order_index)
        for row in rows
    }


def _topic_sort_tuple(
    qtype: str, topic_name: str, topic_rank_map: Optional[Dict[Tuple[str, str], int]] = None
):
    t_key = (topic_name or "").strip().lower()
    t_rank = (topic_rank_map or {}).get(((qtype or "coding").lower(), t_key))
    return (0, t_rank, t_key) if t_rank is not None else (1, 0, t_key)


def _practice_item_sort_key(
    item: QuestionBankItem, topic_rank_map: Optional[Dict[Tuple[str, str], int]] = None
):
    """Canonical ordering: Admin Topic Order -> Easy/Medium/Hard -> Admin practice_order -> Item ID."""
    _, topic, _, diff, _, _, _ = _extract_practice_meta(item)
    p_order = int(getattr(item, "practice_order", 0) or 0)
    order_tuple = (0, p_order) if p_order > 0 else (1, item.id)
    return (
        _topic_sort_tuple(item.question_type, topic, topic_rank_map),
        _DIFFICULTY_RANK.get(diff, 1),
        order_tuple,
        item.id,
    )


def _extract_practice_meta(item: QuestionBankItem):
    payload = item.payload or {}
    topic = (str(item.topic or payload.get("topic") or "Java Coding").strip()) or "Java Coding"
    raw_sub = str(payload.get("subtopic") or "").strip()
    payload_topic = str(payload.get("topic") or "").strip()
    if raw_sub:
        subtopic = raw_sub
    elif payload_topic and payload_topic != topic:
        subtopic = payload_topic
    elif item.subject and item.subject.strip() and item.subject.strip() != "Java Coding":
        subtopic = item.subject.strip()
    else:
        subtopic = "Core"

    difficulty = str(payload.get("difficulty") or "Medium").strip()
    if difficulty not in _DIFFICULTY_MINUTES:
        difficulty = "Medium"
    title = str(payload.get("title") or item.prompt or f"Problem #{item.id}").strip()
    tcs = payload.get("input_testcases") or []
    sample_count = sum(1 for idx, tc in enumerate(tcs) if bool(tc.get("is_sample", idx < 2)))
    return title, topic, subtopic, difficulty, _DIFFICULTY_MINUTES[difficulty], len(tcs), sample_count


def _progress_to_out(bank_item_id: int, prog: Optional[CodingPracticeProgress]) -> CodingPracticeProgressOut:
    if not prog:
        return CodingPracticeProgressOut(bank_item_id=bank_item_id, status="unanswered")
    return CodingPracticeProgressOut(
        bank_item_id=bank_item_id,
        status=prog.status,
        best_passed_count=prog.best_passed_count or 0,
        total_count=prog.total_count or 0,
        last_code=prog.last_code,
        attempts_count=prog.attempts_count or 0,
        last_elapsed_seconds=prog.last_elapsed_seconds or 0,
        best_elapsed_seconds=prog.best_elapsed_seconds,
        solved_at=_ensure_utc(prog.solved_at),
        updated_at=_ensure_utc(prog.updated_at),
    )


@router.get("/practice/questions", response_model=CodingPracticeListResponse)
def list_coding_practice_questions(
    question_type: Optional[str] = None,
    database_key: Optional[str] = None,
    difficulty: Optional[str] = None,
    topic: Optional[str] = None,
    subtopic: Optional[str] = None,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    qt_norm = (question_type or "").strip().lower()
    allowed_types = [qt_norm] if qt_norm in {"coding", "sql"} else ["coding", "sql"]
    topic_rank_map = _load_practice_topic_rank_map(db, allowed_types)
    bank_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type.in_(allowed_types))
        .order_by(QuestionBankItem.id.asc())
        .all()
    )
    bank_items.sort(key=lambda it: _practice_item_sort_key(it, topic_rank_map))
    progress_rows = (
        db.query(CodingPracticeProgress)
        .filter(CodingPracticeProgress.student_id == student.id)
        .all()
    )
    prog_by_item = {row.bank_item_id: row for row in progress_rows}

    summary = {
        "total": 0,
        "solved": 0,
        "attempted": 0,
        "revisit": 0,
        "unanswered": 0,
        "easy_total": 0,
        "easy_solved": 0,
        "medium_total": 0,
        "medium_solved": 0,
        "hard_total": 0,
        "hard_solved": 0,
    }
    topic_acc: Dict[str, Dict] = {}
    all_topics: Set[str] = set()
    all_subtopics: Set[str] = set()
    all_db_keys: Set[str] = set()
    all_rows: List[CodingPracticeQuestionSummaryOut] = []

    for item in bank_items:
        title, t_name, sub_name, diff, rec_mins, tc_count, s_count = _extract_practice_meta(item)
        item_payload = item.payload or {}
        db_k = str(item_payload.get("database_key") or "").strip().lower()
        db_n = str(item_payload.get("database_name") or "").strip()
        if item.question_type == "sql":
            all_db_keys.add(db_k or "custom")
        prog = prog_by_item.get(item.id)
        st = prog.status if prog else "unanswered"

        all_topics.add(t_name)
        all_subtopics.add(sub_name)

        summary["total"] += 1
        if st == "solved":
            summary["solved"] += 1
        elif st == "revisit":
            summary["revisit"] += 1
        elif st == "attempted":
            summary["attempted"] += 1
        else:
            summary["unanswered"] += 1

        diff_key = diff.lower()
        summary[f"{diff_key}_total"] += 1
        if st == "solved":
            summary[f"{diff_key}_solved"] += 1

        if t_name not in topic_acc:
            topic_acc[t_name] = {
                "topic": t_name,
                "total": 0,
                "solved": 0,
                "attempted": 0,
                "revisit": 0,
                "unanswered": 0,
                "easy_total": 0,
                "easy_solved": 0,
                "medium_total": 0,
                "medium_solved": 0,
                "hard_total": 0,
                "hard_solved": 0,
                "subtopics": set(),
            }
        t_stat = topic_acc[t_name]
        t_stat["total"] += 1
        t_stat["subtopics"].add(sub_name)
        if st == "solved":
            t_stat["solved"] += 1
        elif st == "revisit":
            t_stat["revisit"] += 1
        elif st == "attempted":
            t_stat["attempted"] += 1
        else:
            t_stat["unanswered"] += 1
        t_stat[f"{diff_key}_total"] += 1
        if st == "solved":
            t_stat[f"{diff_key}_solved"] += 1

        all_rows.append(
            CodingPracticeQuestionSummaryOut(
                id=item.id,
                question_type=item.question_type,
                title=title,
                prompt=item.prompt,
                subject=item.subject,
                topic=t_name,
                subtopic=sub_name,
                difficulty=diff,
                marks=float(item.marks),
                recommended_minutes=rec_mins,
                testcase_count=tc_count,
                sample_count=s_count,
                database_key=db_k,
                database_name=db_n,
                practice_order=int(getattr(item, "practice_order", 0) or 0),
                status=st,
                best_passed_count=(prog.best_passed_count or 0) if prog else 0,
                total_count=(prog.total_count or tc_count) if prog else tc_count,
                attempts_count=(prog.attempts_count or 0) if prog else 0,
                best_elapsed_seconds=prog.best_elapsed_seconds if prog else None,
                last_elapsed_seconds=(prog.last_elapsed_seconds or 0) if prog else 0,
                solved_at=_ensure_utc(prog.solved_at) if prog else None,
                updated_at=_ensure_utc(prog.updated_at) if prog else None,
            )
        )

    diff_filter = (difficulty or "").strip().lower()
    db_filter = (database_key or "").strip().lower()
    topic_filter = (topic or "").strip().lower()
    sub_filter = (subtopic or "").strip().lower()
    st_filter = (status_filter or "").strip().lower()
    search_q = (search or "").strip().lower()

    filtered_rows = []
    for row in all_rows:
        if db_filter and db_filter != "all":
            row_db = row.database_key.lower() if row.database_key else "custom"
            if row_db != db_filter:
                continue
        if diff_filter and diff_filter != "all" and row.difficulty.lower() != diff_filter:
            continue
        if topic_filter and topic_filter != "all" and row.topic.lower() != topic_filter:
            continue
        if sub_filter and sub_filter != "all" and row.subtopic.lower() != sub_filter:
            continue
        if st_filter and st_filter != "all" and row.status.lower() != st_filter:
            continue
        if search_q and not (
            search_q in row.title.lower()
            or search_q in row.prompt.lower()
            or search_q in row.topic.lower()
            or search_q in row.subtopic.lower()
        ):
            continue
        filtered_rows.append(row)

    topic_qtype_ref = allowed_types[0] if len(allowed_types) == 1 else "coding"
    topics_out = [
        CodingPracticeTopicStatsOut(
            **{k: v for k, v in data.items() if k != "subtopics"},
            subtopics=sorted(data["subtopics"]),
        )
        for data in sorted(
            topic_acc.values(),
            key=lambda x: _topic_sort_tuple(topic_qtype_ref, x["topic"], topic_rank_map),
        )
    ]

    ordered_filter_topics = sorted(
        all_topics,
        key=lambda t: _topic_sort_tuple(topic_qtype_ref, t, topic_rank_map),
    )

    return CodingPracticeListResponse(
        summary=summary,
        topics=topics_out,
        available_filters={
            "topics": ordered_filter_topics,
            "subtopics": sorted(all_subtopics),
            "difficulties": ["Easy", "Medium", "Hard"],
            "databases": sorted(all_db_keys),
        },
        questions=filtered_rows,
    )


@router.get("/practice/questions/{bank_item_id}", response_model=CodingPracticeDetailOut)
def get_coding_practice_question(
    bank_item_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id == bank_item_id, QuestionBankItem.question_type.in_(["coding", "sql"]))
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Coding practice question not found.")

    prog = (
        db.query(CodingPracticeProgress)
        .filter(
            CodingPracticeProgress.student_id == student.id,
            CodingPracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )

    sibling_topic_ranks = _load_practice_topic_rank_map(db, [item.question_type])
    sibling_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type == item.question_type)
        .order_by(QuestionBankItem.id.asc())
        .all()
    )
    sibling_items.sort(key=lambda it: _practice_item_sort_key(it, sibling_topic_ranks))
    canonical_queue_ids = [row.id for row in sibling_items]

    _, topic, subtopic, diff, rec_mins, _, _ = _extract_practice_meta(item)
    view = build_student_question_view(item)
    return CodingPracticeDetailOut(
        id=item.id,
        subject=item.subject,
        topic=topic,
        subtopic=subtopic,
        difficulty=diff,
        recommended_minutes=rec_mins,
        marks=float(item.marks),
        prompt=item.prompt,
        question_type=item.question_type,
        payload=view["payload"],
        progress=_progress_to_out(item.id, prog),
        queue_ids=canonical_queue_ids,
    )


@router.post("/practice/questions/{bank_item_id}/save", response_model=CodingPracticeProgressOut)
def save_coding_practice_draft(
    bank_item_id: int,
    payload: CodingPracticeSaveRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id == bank_item_id, QuestionBankItem.question_type.in_(["coding", "sql"]))
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Coding practice question not found.")

    tc_count = len((item.payload or {}).get("input_testcases") or [])
    prog = (
        db.query(CodingPracticeProgress)
        .filter(
            CodingPracticeProgress.student_id == student.id,
            CodingPracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    if prog is None:
        prog = CodingPracticeProgress(
            student_id=student.id,
            bank_item_id=bank_item_id,
            status="attempted",
            best_passed_count=0,
            total_count=tc_count,
            last_code=payload.code,
            attempts_count=0,
            last_elapsed_seconds=payload.elapsed_seconds,
        )
        db.add(prog)
    else:
        prog.last_code = payload.code
        prog.last_elapsed_seconds = payload.elapsed_seconds
        if prog.status == "unanswered":
            prog.status = "attempted"
        if not prog.total_count:
            prog.total_count = tc_count

    db.commit()
    db.refresh(prog)
    return _progress_to_out(bank_item_id, prog)


@router.patch("/practice/questions/{bank_item_id}/status", response_model=CodingPracticeProgressOut)
def update_coding_practice_status(
    bank_item_id: int,
    payload: CodingPracticeStatusRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id == bank_item_id, QuestionBankItem.question_type.in_(["coding", "sql"]))
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Coding practice question not found.")

    tc_count = len((item.payload or {}).get("input_testcases") or [])
    prog = (
        db.query(CodingPracticeProgress)
        .filter(
            CodingPracticeProgress.student_id == student.id,
            CodingPracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    now = datetime.now(timezone.utc)

    if prog is None:
        if payload.status == "unanswered":
            return CodingPracticeProgressOut(bank_item_id=bank_item_id, status="unanswered", total_count=tc_count)
        prog = CodingPracticeProgress(
            student_id=student.id,
            bank_item_id=bank_item_id,
            status=payload.status,
            best_passed_count=tc_count if payload.status == "solved" else 0,
            total_count=tc_count,
            last_code=None,
            attempts_count=0,
            last_elapsed_seconds=0,
            solved_at=now if payload.status == "solved" else None,
        )
        db.add(prog)
    else:
        prog.status = payload.status
        if payload.status == "unanswered":
            prog.last_code = None
            prog.best_passed_count = 0
            prog.last_elapsed_seconds = 0
            prog.best_elapsed_seconds = None
            prog.solved_at = None
        elif payload.status == "solved" and prog.solved_at is None:
            prog.solved_at = now
        if not prog.total_count:
            prog.total_count = tc_count

    db.commit()
    db.refresh(prog)
    return _progress_to_out(bank_item_id, prog)



@router.post("/practice/questions/{bank_item_id}/submit", response_model=CodingPracticeProgressOut)
def submit_coding_practice_attempt(
    bank_item_id: int,
    payload: CodingPracticeSubmitRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id == bank_item_id, QuestionBankItem.question_type.in_(["coding", "sql"]))
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Coding practice question not found.")

    actual_total = len((item.payload or {}).get("input_testcases") or [])
    effective_total = payload.total_count or actual_total
    clamped_passed = max(0, min(payload.passed_count, effective_total)) if effective_total > 0 else 0
    is_solved_now = effective_total > 0 and clamped_passed >= effective_total
    now = datetime.now(timezone.utc)

    prog = (
        db.query(CodingPracticeProgress)
        .filter(
            CodingPracticeProgress.student_id == student.id,
            CodingPracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    if prog is None:
        prog = CodingPracticeProgress(
            student_id=student.id,
            bank_item_id=bank_item_id,
            status="solved" if is_solved_now else "attempted",
            best_passed_count=clamped_passed,
            total_count=effective_total,
            last_code=payload.code,
            attempts_count=1,
            last_elapsed_seconds=payload.elapsed_seconds,
            best_elapsed_seconds=payload.elapsed_seconds if is_solved_now else None,
            solved_at=now if is_solved_now else None,
        )
        db.add(prog)
    else:
        prog.attempts_count = (prog.attempts_count or 0) + 1
        prog.last_code = payload.code
        prog.last_elapsed_seconds = payload.elapsed_seconds
        prog.total_count = effective_total
        prog.best_passed_count = max(prog.best_passed_count or 0, clamped_passed)
        if is_solved_now:
            if prog.status != "revisit":
                prog.status = "solved"
            if prog.solved_at is None:
                prog.solved_at = now
            if prog.best_elapsed_seconds is None:
                prog.best_elapsed_seconds = payload.elapsed_seconds
            else:
                prog.best_elapsed_seconds = min(prog.best_elapsed_seconds, payload.elapsed_seconds)
        elif prog.status == "unanswered":
            prog.status = "attempted"

    db.commit()
    db.refresh(prog)
    return _progress_to_out(bank_item_id, prog)


def _compute_activity_heatmap_and_streaks(
    daily_counts: Dict[str, int],
) -> tuple[List[StudentProfileHeatmapDayOut], int, int, int, int]:
    today = datetime.now(timezone.utc).date()
    start_day = today - timedelta(days=364)
    heatmap: List[StudentProfileHeatmapDayOut] = []
    total_submissions_year = 0
    active_days = 0
    max_streak = 0
    running_streak = 0

    for offset in range(365):
        day = start_day + timedelta(days=offset)
        iso = day.isoformat()
        cnt = daily_counts.get(iso, 0)
        heatmap.append(StudentProfileHeatmapDayOut(date=iso, count=cnt))
        if cnt > 0:
            total_submissions_year += cnt
            active_days += 1
            running_streak += 1
            if running_streak > max_streak:
                max_streak = running_streak
        else:
            running_streak = 0

    current_streak = 0
    for offset in range(364, -1, -1):
        day = start_day + timedelta(days=offset)
        if daily_counts.get(day.isoformat(), 0) > 0:
            current_streak += 1
        elif offset == 364:
            # Allow unbroken streak through yesterday if today has no submissions yet
            continue
        else:
            break

    return heatmap, total_submissions_year, active_days, max_streak, current_streak


def _compute_leaderboard_entries(
    db: Session,
    current_student_id: int,
    extra_student: Optional[User] = None,
) -> tuple[List[StudentLeaderboardEntryOut], int]:
    all_students = (
        db.query(User)
        .filter(User.role == "student", User.is_active == True)  # noqa: E712
        .order_by(User.id.asc())
        .all()
    )
    student_by_id: Dict[int, User] = {u.id: u for u in all_students}
    if extra_student is not None and extra_student.id not in student_by_id:
        student_by_id[extra_student.id] = extra_student

    bank_items = (
        db.query(QuestionBankItem.id, QuestionBankItem.question_type, QuestionBankItem.payload, QuestionBankItem.subject, QuestionBankItem.topic)
        .filter(QuestionBankItem.question_type.in_(["coding", "sql"]))
        .all()
    )
    item_meta: Dict[int, tuple[str, str]] = {}
    for bid, qtype, qpayload, _subj, _top in bank_items:
        p = qpayload if isinstance(qpayload, dict) else {}
        diff = str(p.get("difficulty") or "Medium").strip().capitalize()
        if diff not in {"Easy", "Medium", "Hard"}:
            diff = "Medium"
        item_meta[bid] = (qtype, diff)
    total_problems = len(item_meta)

    daily_by_student: Dict[int, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    coding_solved_by_student: Dict[int, int] = defaultdict(int)
    sql_solved_by_student: Dict[int, int] = defaultdict(int)
    diff_solved_by_student: Dict[int, Dict[str, int]] = defaultdict(lambda: {"Easy": 0, "Medium": 0, "Hard": 0})

    for prog in db.query(CodingPracticeProgress).all():
        sid = prog.student_id
        dt = _ensure_utc(prog.solved_at) or _ensure_utc(prog.updated_at) or _ensure_utc(prog.created_at)
        if dt is not None:
            daily_by_student[sid][dt.date().isoformat()] += max(1, prog.attempts_count or 1)
        if prog.status == "solved" and prog.bank_item_id in item_meta:
            qtype, diff = item_meta[prog.bank_item_id]
            if qtype == "sql":
                sql_solved_by_student[sid] += 1
            else:
                coding_solved_by_student[sid] += 1
            diff_solved_by_student[sid][diff] += 1

    mcq_solved_by_student: Dict[int, int] = defaultdict(int)
    for oprog in db.query(ObjectivePracticeProgress).all():
        sid = oprog.student_id
        dt = _ensure_utc(oprog.solved_at) or _ensure_utc(oprog.updated_at) or _ensure_utc(oprog.created_at)
        if dt is not None:
            daily_by_student[sid][dt.date().isoformat()] += max(1, oprog.attempts_count or 1)
        if oprog.status == "solved":
            mcq_solved_by_student[sid] += 1

    quiz_pcts_by_student: Dict[int, List[float]] = defaultdict(list)
    quiz_ids_by_student: Dict[int, Set[int]] = defaultdict(set)
    for att in (
        db.query(QuizAttempt)
        .filter(QuizAttempt.status != "in_progress")
        .all()
    ):
        sid = att.student_id
        if att.percentage is not None:
            quiz_pcts_by_student[sid].append(float(att.percentage))
        quiz_ids_by_student[sid].add(att.quiz_id)
        dt = _ensure_utc(att.submitted_at) or _ensure_utc(att.started_at)
        if dt is not None:
            daily_by_student[sid][dt.date().isoformat()] += 1

    raw_rows = []
    for sid, stu in student_by_id.items():
        c_solved = coding_solved_by_student.get(sid, 0)
        s_solved = sql_solved_by_student.get(sid, 0)
        total_solved = c_solved + s_solved
        pcts = quiz_pcts_by_student.get(sid, [])
        avg_pct = round(sum(pcts) / len(pcts), 2) if pcts else 0.0
        _, _, active_days, max_streak, current_streak = _compute_activity_heatmap_and_streaks(
            daily_by_student.get(sid, {})
        )
        diffs = diff_solved_by_student.get(sid, {})
        raw_rows.append(
            {
                "student_id": sid,
                "name": stu.name,
                "joined_at": _ensure_utc(stu.created_at),
                "total_solved": total_solved,
                "coding_solved": c_solved,
                "sql_solved": s_solved,
                "mcq_solved": mcq_solved_by_student.get(sid, 0),
                "total_problems": total_problems,
                "easy_solved": diffs.get("Easy", 0),
                "medium_solved": diffs.get("Medium", 0),
                "hard_solved": diffs.get("Hard", 0),
                "max_streak": max_streak,
                "current_streak": current_streak,
                "active_days": active_days,
                "quiz_avg_percentage": avg_pct,
                "quizzes_attended": len(quiz_ids_by_student.get(sid, set())),
                "is_current_user": sid == current_student_id,
            }
        )

    raw_rows.sort(
        key=lambda r: (r["total_solved"], r["max_streak"], r["quiz_avg_percentage"], -r["student_id"]),
        reverse=True,
    )

    entries = [
        StudentLeaderboardEntryOut(rank=idx, **row)
        for idx, row in enumerate(raw_rows, start=1)
    ]
    return entries, total_problems


def _build_student_profile_response(
    target_student: User,
    viewer_student_id: int,
    db: Session,
    *,
    include_private_contact: bool = True,
) -> StudentProfileResponse:
    bank_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type.in_(["coding", "sql"]))
        .order_by(QuestionBankItem.id.asc())
        .all()
    )
    progress_rows = (
        db.query(CodingPracticeProgress)
        .filter(CodingPracticeProgress.student_id == target_student.id)
        .all()
    )
    prog_by_item = {row.bank_item_id: row for row in progress_rows}

    # Build coding stats + topic breakdown
    coding_summary = {
        "total": 0,
        "solved": 0,
        "attempted": 0,
        "revisit": 0,
        "unanswered": 0,
        "easy_total": 0,
        "easy_solved": 0,
        "medium_total": 0,
        "medium_solved": 0,
        "hard_total": 0,
        "hard_solved": 0,
    }
    topic_acc: Dict[str, Dict] = {}
    recent_solved_rows: List[CodingPracticeQuestionSummaryOut] = []
    recent_attempted_rows: List[CodingPracticeQuestionSummaryOut] = []

    for item in bank_items:
        title, t_name, sub_name, diff, rec_mins, tc_count, s_count = _extract_practice_meta(item)
        prog = prog_by_item.get(item.id)
        st = prog.status if prog else "unanswered"

        coding_summary["total"] += 1
        diff_key = diff.lower()
        coding_summary[f"{diff_key}_total"] += 1
        if st == "solved":
            coding_summary["solved"] += 1
            coding_summary[f"{diff_key}_solved"] += 1
        elif st == "revisit":
            coding_summary["revisit"] += 1
        elif st == "attempted":
            coding_summary["attempted"] += 1
        else:
            coding_summary["unanswered"] += 1

        if t_name not in topic_acc:
            topic_acc[t_name] = {
                "topic": t_name,
                "total": 0,
                "solved": 0,
                "attempted": 0,
                "revisit": 0,
                "unanswered": 0,
                "easy_total": 0,
                "easy_solved": 0,
                "medium_total": 0,
                "medium_solved": 0,
                "hard_total": 0,
                "hard_solved": 0,
                "subtopics": [],
            }
        t_stat = topic_acc[t_name]
        t_stat["total"] += 1
        t_stat[f"{diff_key}_total"] += 1
        if st == "solved":
            t_stat["solved"] += 1
            t_stat[f"{diff_key}_solved"] += 1
        elif st == "revisit":
            t_stat["revisit"] += 1
        elif st == "attempted":
            t_stat["attempted"] += 1
        else:
            t_stat["unanswered"] += 1

        summary_row = CodingPracticeQuestionSummaryOut(
            id=item.id,
            question_type=item.question_type,
            title=title,
            prompt=item.prompt,
            subject=item.subject,
            topic=t_name,
            subtopic=sub_name,
            difficulty=diff,
            marks=float(item.marks),
            recommended_minutes=rec_mins,
            testcase_count=tc_count,
            sample_count=s_count,
            status=st,
            best_passed_count=(prog.best_passed_count or 0) if prog else 0,
            total_count=(prog.total_count or tc_count) if prog else tc_count,
            attempts_count=(prog.attempts_count or 0) if prog else 0,
            best_elapsed_seconds=prog.best_elapsed_seconds if prog else None,
            last_elapsed_seconds=(prog.last_elapsed_seconds or 0) if prog else 0,
            solved_at=_ensure_utc(prog.solved_at) if prog else None,
            updated_at=_ensure_utc(prog.updated_at) if prog else None,
        )
        if st == "solved":
            recent_solved_rows.append(summary_row)
        elif st == "attempted":
            recent_attempted_rows.append(summary_row)

    recent_solved_rows.sort(
        key=lambda r: (r.solved_at or r.updated_at or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    recent_attempted_rows.sort(
        key=lambda r: (r.updated_at or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )

    # Quiz history & summary for target student
    completed_attempts = (
        db.query(QuizAttempt)
        .options(selectinload(QuizAttempt.quiz))
        .filter(QuizAttempt.student_id == target_student.id, QuizAttempt.status != "in_progress")
        .order_by(QuizAttempt.submitted_at.desc())
        .all()
    )
    passed_attempts = sum(1 for a in completed_attempts if a.passed)
    avg_quiz_pct = (
        round(
            sum(float(a.percentage or 0.0) for a in completed_attempts) / len(completed_attempts),
            2,
        )
        if completed_attempts
        else 0.0
    )
    best_quiz_pct = (
        round(max(float(a.percentage or 0.0) for a in completed_attempts), 2)
        if completed_attempts
        else 0.0
    )
    unique_quizzes = len({a.quiz_id for a in completed_attempts})

    recent_quizzes_out = []
    for att in completed_attempts[:15]:
        started = _ensure_utc(att.started_at)
        submitted = _ensure_utc(att.submitted_at) or started
        details = att.graded_details or []
        correct_in_att = sum(1 for d in details if isinstance(d, dict) and d.get("is_correct"))
        recent_quizzes_out.append(
            StudentAllResultsAttemptOut(
                attempt_id=att.id,
                assignment_id=att.assignment_id,
                quiz_id=att.quiz_id,
                quiz_title=att.quiz.title if att.quiz else f"Quiz #{att.quiz_id}",
                attempt_number=att.attempt_number or 1,
                max_attempts=(att.quiz.max_attempts or 1) if att.quiz else 1,
                status=att.status,
                score=att.score or 0.0,
                max_score=att.max_score,
                percentage=att.percentage or 0.0,
                passed=bool(att.passed),
                violation_count=att.violation_count,
                max_violations=att.quiz.max_violations if att.quiz else 3,
                correct_count=correct_in_att,
                total_questions=len(details),
                duration_seconds=max(0, int((submitted - started).total_seconds())),
                started_at=started,
                submitted_at=submitted,
            )
        )

    leaderboard_entries, _ = _compute_leaderboard_entries(
        db,
        current_student_id=viewer_student_id,
        extra_student=target_student,
    )
    target_rank = next(
        (e.rank for e in leaderboard_entries if e.student_id == target_student.id),
        1,
    )

    # 365-Day Activity Heatmap from actual coding practice, MCQ practice & quiz timestamps
    daily_counts: Dict[str, int] = defaultdict(int)
    for prog in progress_rows:
        dt = _ensure_utc(prog.solved_at) or _ensure_utc(prog.updated_at) or _ensure_utc(prog.created_at)
        if dt is not None:
            daily_counts[dt.date().isoformat()] += max(1, prog.attempts_count or 1)
    for att in completed_attempts:
        dt = _ensure_utc(att.submitted_at) or _ensure_utc(att.started_at)
        if dt is not None:
            daily_counts[dt.date().isoformat()] += 1
    obj_progress_rows = (
        db.query(ObjectivePracticeProgress)
        .filter(ObjectivePracticeProgress.student_id == target_student.id)
        .all()
    )
    for oprog in obj_progress_rows:
        dt = _ensure_utc(oprog.solved_at) or _ensure_utc(oprog.updated_at) or _ensure_utc(oprog.created_at)
        if dt is not None:
            daily_counts[dt.date().isoformat()] += max(1, oprog.attempts_count or 1)

    heatmap, total_submissions_year, active_days, max_streak, current_streak = (
        _compute_activity_heatmap_and_streaks(daily_counts)
    )

    topic_breakdown = [
        CodingPracticeTopicStatsOut(**data)
        for data in sorted(topic_acc.values(), key=lambda x: (-x["solved"], x["topic"].lower()))
    ]

    from app.api.routes.friendly_match import build_friendly_match_profile_payload

    friendly_stats = build_friendly_match_profile_payload(db, target_student.id)

    return StudentProfileResponse(
        student={
            "id": target_student.id,
            "name": target_student.name,
            "email": target_student.email if include_private_contact else None,
            "phone": target_student.phone if include_private_contact else None,
            "created_at": _ensure_utc(target_student.created_at),
            "is_current_user": target_student.id == viewer_student_id,
        },
        rank=target_rank,
        total_students=len(leaderboard_entries),
        coding_summary=coding_summary,
        quiz_summary={
            "total_quizzes_attended": unique_quizzes,
            "total_attempts": len(completed_attempts),
            "passed_attempts": passed_attempts,
            "average_percentage": avg_quiz_pct,
            "best_percentage": best_quiz_pct,
        },
        topic_breakdown=topic_breakdown,
        heatmap=heatmap,
        heatmap_stats={
            "total_submissions_year": total_submissions_year,
            "active_days": active_days,
            "max_streak": max_streak,
            "current_streak": current_streak,
        },
        recent_solved=recent_solved_rows[:15],
        recent_attempted=recent_attempted_rows[:15],
        recent_quizzes=recent_quizzes_out,
        friendly_match_stats=friendly_stats,
    )


@router.get("/leaderboard", response_model=StudentLeaderboardResponse)
def get_student_leaderboard(
    search: Optional[str] = Query(default=None),
    sort_by: str = Query(default="rank"),
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    entries, total_problems = _compute_leaderboard_entries(
        db,
        current_student_id=student.id,
        extra_student=student,
    )
    my_rank = next((e.rank for e in entries if e.student_id == student.id), 1)

    filtered = entries
    if search and search.strip():
        q = search.strip().lower()
        filtered = [e for e in filtered if q in (e.name or "").lower()]

    if sort_by == "solved":
        filtered = sorted(
            filtered,
            key=lambda e: (-e.total_solved, -e.max_streak, e.rank),
        )
    elif sort_by == "max_streak":
        filtered = sorted(
            filtered,
            key=lambda e: (-e.max_streak, -e.total_solved, e.rank),
        )
    elif sort_by == "quiz_avg":
        filtered = sorted(
            filtered,
            key=lambda e: (-e.quiz_avg_percentage, -e.total_solved, e.rank),
        )

    return StudentLeaderboardResponse(
        current_student_id=student.id,
        my_rank=my_rank,
        total_students=len(entries),
        total_problems=total_problems,
        entries=filtered,
    )


@router.get("/leaderboard/{target_student_id}/profile", response_model=StudentProfileResponse)
def get_peer_student_profile(
    target_student_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    target_student = (
        db.query(User)
        .filter(
            User.id == target_student_id,
            User.role == "student",
            User.is_active == True,  # noqa: E712
        )
        .first()
    )
    if not target_student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student profile not found.",
        )

    return _build_student_profile_response(
        target_student,
        viewer_student_id=student.id,
        db=db,
        include_private_contact=(target_student.id == student.id),
    )


@router.get(
    "/leaderboard/{target_student_id}/submissions/{bank_item_id}",
    response_model=StudentPracticeSubmissionDetailOut,
)
def get_student_practice_submission_detail(
    target_student_id: int,
    bank_item_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    target_student = (
        db.query(User)
        .filter(
            User.id == target_student_id,
            User.role == "student",
            User.is_active == True,  # noqa: E712
        )
        .first()
    )
    if not target_student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student profile not found.",
        )

    item = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.id == bank_item_id,
            QuestionBankItem.question_type.in_(["coding", "sql"]),
        )
        .first()
    )
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Practice problem not found.",
        )

    prog = (
        db.query(CodingPracticeProgress)
        .filter(
            CodingPracticeProgress.student_id == target_student.id,
            CodingPracticeProgress.bank_item_id == item.id,
        )
        .first()
    )
    if not prog or prog.status == "unanswered":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No recorded submission for this student on this problem.",
        )

    title, t_name, _, diff, rec_mins, tc_count, _ = _extract_practice_meta(item)
    payload = item.payload or {}
    db_k = str(payload.get("database_key") or "").strip().lower()
    db_n = str(payload.get("database_name") or "").strip()
    examples_raw = payload.get("example_testcases") or []
    clean_examples = [ex for ex in examples_raw if isinstance(ex, dict)][:4]
    constraints_raw = payload.get("constraints") or []
    clean_constraints = [str(c) for c in constraints_raw if c]

    return StudentPracticeSubmissionDetailOut(
        student_id=target_student.id,
        student_name=target_student.name,
        bank_item_id=item.id,
        question_type=item.question_type,
        title=title,
        prompt=item.prompt or title,
        description=str(payload.get("description") or item.prompt or ""),
        topic=t_name,
        difficulty=diff,
        marks=float(item.marks),
        recommended_minutes=rec_mins,
        database_key=db_k,
        database_name=db_n,
        constraints=clean_constraints,
        example_testcases=clean_examples,
        language="sql" if item.question_type == "sql" else "java",
        status=prog.status,
        code=prog.last_code,
        best_passed_count=prog.best_passed_count or 0,
        total_count=prog.total_count or tc_count,
        attempts_count=prog.attempts_count or 0,
        best_elapsed_seconds=prog.best_elapsed_seconds,
        last_elapsed_seconds=prog.last_elapsed_seconds or 0,
        solved_at=_ensure_utc(prog.solved_at),
        updated_at=_ensure_utc(prog.updated_at),
    )


@router.get("/profile", response_model=StudentProfileResponse)
def get_my_profile(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    return _build_student_profile_response(
        student,
        viewer_student_id=student.id,
        db=db,
        include_private_contact=True,
    )


@router.patch("/profile", response_model=StudentProfileResponse)
def update_my_profile(
    payload: StudentProfileUpdateRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    cleaned_name = payload.name.strip()
    if len(cleaned_name) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Full name must be at least 2 characters.",
        )

    cleaned_phone = payload.phone.strip() if payload.phone else None
    if cleaned_phone and len(cleaned_phone) < 7:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Phone number must be at least 7 digits.",
        )

    if payload.new_password:
        if not payload.current_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter your current password to set a new password.",
            )
        if not verify_password(payload.current_password, student.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect.",
            )
        student.password_hash = hash_password(payload.new_password)

    student.name = cleaned_name
    student.phone = cleaned_phone
    db.commit()
    db.refresh(student)
    return get_my_profile(student=student, db=db)


@router.get("/attempts/{attempt_id}/result", response_model=StudentAttemptResultOut)
def get_my_attempt_result(
    attempt_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    attempt = _get_active_student_attempt(db, attempt_id, student.id)
    if attempt.status == "in_progress":
        if not _check_and_handle_timeout(db, attempt):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This quiz attempt is still in progress.",
            )

    return StudentAttemptResultOut(
        attempt_id=attempt.id,
        attempt_number=attempt.attempt_number or 1,
        max_attempts=attempt.quiz.max_attempts or 1,
        quiz_id=attempt.quiz_id,
        quiz_title=attempt.quiz.title,
        status=attempt.status,
        score=attempt.score or 0.0,
        max_score=attempt.max_score,
        percentage=attempt.percentage or 0.0,
        passed=bool(attempt.passed),
        violation_count=attempt.violation_count,
        max_violations=attempt.quiz.max_violations,
        started_at=_ensure_utc(attempt.started_at),
        submitted_at=_ensure_utc(attempt.submitted_at),
        graded_details=attempt.graded_details or [],
    )


OBJECTIVE_PRACTICE_TYPES = ("mcq", "fillup", "match", "true_false")


def _build_mcq_check_response(
    item: QuestionBankItem,
    prog: ObjectivePracticeProgress,
    graded: Optional[Dict] = None,
) -> McqPracticeCheckResponse:
    result = graded if graded is not None else grade_question(item, prog.last_answer)
    correct_opt_idx = (
        (item.payload or {}).get("correct_option_index")
        if item.question_type == "mcq"
        else None
    )
    return McqPracticeCheckResponse(
        bank_item_id=item.id,
        status=prog.status,
        is_correct=bool(result["is_correct"]),
        earned_marks=float(result["earned_marks"]),
        max_marks=float(result["max_marks"]),
        student_answer=result["student_answer"],
        correct_answer=result["correct_answer"],
        correct_option_index=correct_opt_idx,
        explanation=result.get("explanation"),
        last_answer=prog.last_answer,
        attempts_count=prog.attempts_count or 0,
        solved_at=_ensure_utc(prog.solved_at),
        updated_at=_ensure_utc(prog.updated_at),
    )


def _objective_question_view(student_id: int, item: QuestionBankItem) -> Dict:
    shuffled_right = None
    if item.question_type == "match":
        pairs = (item.payload or {}).get("pairs", [])
        shuffled_right = [pair.get("right", "") for pair in pairs]
        rng = random.Random(f"{student_id}:{item.id}")
        rng.shuffle(shuffled_right)
    view = build_student_question_view(item, shuffled_right=shuffled_right)
    return view.get("payload") or {}


@router.get("/mcq-practice/questions", response_model=McqPracticeListResponse)
def list_mcq_practice_questions(
    question_type: Optional[str] = None,
    subject: Optional[str] = None,
    topic: Optional[str] = None,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    page: Optional[int] = Query(default=None, ge=1),
    page_size: int = Query(default=25, ge=1, le=500),
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    bank_items = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.question_type.in_(OBJECTIVE_PRACTICE_TYPES),
            QuestionBankItem.is_practice == True,  # noqa: E712
        )
        .order_by(QuestionBankItem.id.asc())
        .all()
    )
    progress_rows = (
        db.query(ObjectivePracticeProgress)
        .filter(ObjectivePracticeProgress.student_id == student.id)
        .all()
    )
    prog_by_item = {row.bank_item_id: row for row in progress_rows}

    summary: Dict[str, object] = {
        "total": 0,
        "solved": 0,
        "revisit": 0,
        "attempted": 0,
        "unanswered": 0,
        "by_type": {
            qtype: {"total": 0, "solved": 0, "revisit": 0, "attempted": 0, "unanswered": 0}
            for qtype in OBJECTIVE_PRACTICE_TYPES
        },
    }
    subject_acc: Dict[str, Dict] = {}
    all_subjects: Set[str] = set()
    all_topics: Set[str] = set()
    topics_by_subject: Dict[str, Set[str]] = defaultdict(set)
    all_rows: List[McqPracticeQuestionOut] = []

    for item in bank_items:
        q_type = item.question_type
        subj_name = (item.subject or "General").strip() or "General"
        topic_name = (item.topic or "General").strip() or "General"
        prog = prog_by_item.get(item.id)
        st = prog.status if prog else "unanswered"

        all_subjects.add(subj_name)
        all_topics.add(topic_name)
        topics_by_subject[subj_name].add(topic_name)

        summary["total"] = int(summary["total"]) + 1
        summary[st if st in ("solved", "revisit", "attempted") else "unanswered"] = (
            int(summary[st if st in ("solved", "revisit", "attempted") else "unanswered"]) + 1
        )
        type_bucket = summary["by_type"][q_type]  # type: ignore[index]
        type_bucket["total"] += 1
        type_bucket[st if st in ("solved", "revisit", "attempted") else "unanswered"] += 1

        if subj_name not in subject_acc:
            subject_acc[subj_name] = {
                "subject": subj_name,
                "total": 0,
                "solved": 0,
                "revisit": 0,
                "attempted": 0,
                "unanswered": 0,
                "topics": set(),
            }
        s_stat = subject_acc[subj_name]
        s_stat["total"] += 1
        s_stat["topics"].add(topic_name)
        s_stat[st if st in ("solved", "revisit", "attempted") else "unanswered"] += 1

        last_check = None
        if prog and prog.last_answer is not None and st != "unanswered":
            last_check = _build_mcq_check_response(item, prog)

        all_rows.append(
            McqPracticeQuestionOut(
                id=item.id,
                subject=subj_name,
                topic=topic_name,
                question_type=q_type,
                prompt=item.prompt,
                marks=float(item.marks),
                payload=_objective_question_view(student.id, item),
                status=st,
                is_correct=bool(prog.is_correct) if prog else False,
                earned_marks=float(prog.earned_marks or 0.0) if prog else 0.0,
                attempts_count=(prog.attempts_count or 0) if prog else 0,
                last_answer=prog.last_answer if (prog and st != "unanswered") else None,
                last_check=last_check,
                solved_at=_ensure_utc(prog.solved_at) if prog else None,
                updated_at=_ensure_utc(prog.updated_at) if prog else None,
            )
        )

    type_filter = (question_type or "").strip().lower()
    subj_filter = (subject or "").strip().lower()
    topic_filter = (topic or "").strip().lower()
    st_filter = (status_filter or "").strip().lower()
    search_q = (search or "").strip().lower()

    filtered_rows = []
    for row in all_rows:
        if type_filter and type_filter != "all" and row.question_type.lower() != type_filter:
            continue
        if subj_filter and subj_filter != "all" and row.subject.lower() != subj_filter:
            continue
        if topic_filter and topic_filter != "all" and row.topic.lower() != topic_filter:
            continue
        if st_filter and st_filter != "all" and row.status.lower() != st_filter:
            continue
        if search_q and not (
            search_q in row.prompt.lower()
            or search_q in row.subject.lower()
            or search_q in row.topic.lower()
            or search_q in row.question_type.lower()
        ):
            continue
        filtered_rows.append(row)

    total_count = len(filtered_rows)
    total_pages = None
    resp_page = None
    if page is not None:
        total_pages = max(1, (total_count + page_size - 1) // page_size)
        safe_page = min(page, total_pages)
        start_idx = (safe_page - 1) * page_size
        paged_rows = filtered_rows[start_idx : start_idx + page_size]
        resp_page = safe_page
    else:
        paged_rows = filtered_rows

    subjects_out = [
        McqPracticeSubjectStatsOut(
            **{k: v for k, v in data.items() if k != "topics"},
            topics=sorted(data["topics"]),
        )
        for data in sorted(subject_acc.values(), key=lambda x: x["subject"].lower())
    ]

    return McqPracticeListResponse(
        total_count=total_count,
        page=resp_page,
        page_size=page_size if resp_page is not None else None,
        total_pages=total_pages,
        summary=summary,
        subjects=subjects_out,
        available_filters={
            "question_types": list(OBJECTIVE_PRACTICE_TYPES),
            "subjects": sorted(all_subjects),
            "topics": sorted(all_topics),
            "topics_by_subject": {k: sorted(v) for k, v in sorted(topics_by_subject.items())},
        },
        questions=paged_rows,
    )


@router.post("/mcq-practice/questions/{bank_item_id}/check", response_model=McqPracticeCheckResponse)
def check_mcq_practice_question(
    bank_item_id: int,
    payload: McqPracticeCheckRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.id == bank_item_id,
            QuestionBankItem.question_type.in_(OBJECTIVE_PRACTICE_TYPES),
            QuestionBankItem.is_practice == True,  # noqa: E712
        )
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Practice question not found.")

    graded = grade_question(item, payload.answer)
    if graded["student_answer"] is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide an answer before checking.",
        )

    prog = (
        db.query(ObjectivePracticeProgress)
        .filter(
            ObjectivePracticeProgress.student_id == student.id,
            ObjectivePracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    now = datetime.now(timezone.utc)
    is_correct = bool(graded["is_correct"])
    earned_marks = float(graded["earned_marks"])

    if prog is None:
        prog = ObjectivePracticeProgress(
            student_id=student.id,
            bank_item_id=bank_item_id,
            status="solved" if is_correct else "attempted",
            last_answer=payload.answer,
            is_correct=is_correct,
            earned_marks=earned_marks,
            attempts_count=1,
            solved_at=now if is_correct else None,
        )
        db.add(prog)
    else:
        prog.last_answer = payload.answer
        prog.is_correct = is_correct
        prog.earned_marks = earned_marks
        prog.attempts_count = (prog.attempts_count or 0) + 1
        # Keep Revisit sticky so students can re-practice flagged questions repeatedly
        if prog.status != "revisit":
            prog.status = "solved" if is_correct else "attempted"
        if is_correct and prog.solved_at is None:
            prog.solved_at = now

    db.commit()
    db.refresh(prog)
    return _build_mcq_check_response(item, prog, graded=graded)


@router.patch("/mcq-practice/questions/{bank_item_id}/status", response_model=McqPracticeCheckResponse)
def update_mcq_practice_status(
    bank_item_id: int,
    payload: McqPracticeStatusRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.id == bank_item_id,
            QuestionBankItem.question_type.in_(OBJECTIVE_PRACTICE_TYPES),
            QuestionBankItem.is_practice == True,  # noqa: E712
        )
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Practice question not found.")

    prog = (
        db.query(ObjectivePracticeProgress)
        .filter(
            ObjectivePracticeProgress.student_id == student.id,
            ObjectivePracticeProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    now = datetime.now(timezone.utc)

    if prog is None:
        if payload.status == "unanswered":
            return McqPracticeCheckResponse(
                bank_item_id=item.id,
                status="unanswered",
                is_correct=False,
                earned_marks=0.0,
                max_marks=float(item.marks),
                attempts_count=0,
            )
        prog = ObjectivePracticeProgress(
            student_id=student.id,
            bank_item_id=bank_item_id,
            status=payload.status,
            is_correct=payload.status == "solved",
            earned_marks=float(item.marks) if payload.status == "solved" else 0.0,
            attempts_count=0,
            solved_at=now if payload.status == "solved" else None,
        )
        db.add(prog)
    else:
        prog.status = payload.status
        if payload.status == "unanswered":
            prog.last_answer = None
            prog.is_correct = False
            prog.earned_marks = 0.0
            prog.solved_at = None
        elif payload.status == "solved" and prog.solved_at is None:
            prog.solved_at = now

    db.commit()
    db.refresh(prog)
    if prog.status == "unanswered":
        return McqPracticeCheckResponse(
            bank_item_id=item.id,
            status="unanswered",
            is_correct=False,
            earned_marks=0.0,
            max_marks=float(item.marks),
            last_answer=None,
            attempts_count=prog.attempts_count or 0,
            solved_at=None,
            updated_at=_ensure_utc(prog.updated_at),
        )
    return _build_mcq_check_response(item, prog)
