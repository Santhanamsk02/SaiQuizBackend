from collections import defaultdict
from datetime import datetime, timedelta, timezone
import random
from typing import Dict, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_student
from app.db.session import get_db
from app.models.entities import Question, Quiz, QuizAssignment, QuizAttempt, User, ViolationLog
from app.schemas.student import (
    CheckAnswerRequest,
    CheckAnswerResponse,
    RecordViolationRequest,
    RecordViolationResponse,
    SaveDraftAnswerRequest,
    StartAttemptResponse,
    StudentAllResultsAttemptOut,
    StudentAllResultsResponse,
    StudentAssignmentOut,
    StudentAttemptResultOut,
    StudentAttemptSummaryOut,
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


@router.get("/assignments", response_model=List[StudentAssignmentOut])
def list_my_assignments(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    assignments = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
        )
        .filter(QuizAssignment.student_id == student.id)
        .order_by(QuizAssignment.assigned_at.desc())
        .all()
    )

    now = datetime.now(timezone.utc)
    result: List[StudentAssignmentOut] = []
    for a in assignments:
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

        result.append(
            StudentAssignmentOut(
                assignment_id=a.id,
                quiz_id=quiz.id,
                quiz_title=quiz.title,
                quiz_description=quiz.description,
                duration_minutes=quiz.duration_minutes,
                passing_percentage=quiz.passing_percentage,
                max_violations=quiz.max_violations,
                show_answer=bool(quiz.show_answer),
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
        )
    return result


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
    if question.question_type == "coding":
        # Never expose full Java solution code during instant check; return only failing testcase info.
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
                "input": tc.get("input"),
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
        "partial": is_partial,
    }

    locked_map[qid_str] = reveal_record
    draft_map = dict(attempt.draft_answers or {})
    draft_map[qid_str] = effective_answer

    attempt.locked_answers = locked_map
    attempt.draft_answers = draft_map
    db.commit()

    return CheckAnswerResponse(
        **{k: v for k, v in reveal_record.items() if k != "partial"},
        locked=not is_partial,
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
