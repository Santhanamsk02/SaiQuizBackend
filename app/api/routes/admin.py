from collections import defaultdict
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_admin
from app.core.security import generate_temp_password, hash_password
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
)
from app.schemas.admin import (
    AssignQuizRequest,
    AssignQuizResponse,
    AssignmentOut,
    AttemptDetailOut,
    AttemptResultRow,
    BulkDeleteBankRequest,
    BulkDeleteBankResponse,
    BulkUploadBankResponse,
    ParseUploadQuestionsResponse,
    ParsedQuestionPreview,
    PracticeOrderUpdateRequest,
    PracticeOrderUpdateResponse,
    PracticeTopicOrderOut,
    PracticeTopicOrderUpdateRequest,
    QuestionBankItemCreate,
    QuestionBankItemOut,
    QuestionBankItemUpdate,
    QuestionBankListResponse,
    QuestionBankSubjectGroup,
    QuestionBankTopicGroup,
    QuestionOut,
    QuizCreate,
    QuizDetailOut,
    QuizResultsResponse,
    QuizSummaryOut,
    QuizUpdate,
    StudentCreate,
    StudentCreatedResponse,
    StudentOut,
    StudentPasswordResetResponse,
    StudentResultsResponse,
    StudentUpdate,
    ViolationLogOut,
)
from app.services.bulk_import import (
    build_sample_csv_bytes,
    build_sample_docx_bytes,
    build_sample_xlsx_bytes,
    parse_questions_file,
)
from app.services.sections import (
    compute_sections_effective_count,
    validate_sections_capacity,
)

from app.schemas.admin import validate_and_normalize_question_payload

router = APIRouter(prefix="/admin", tags=["Admin"])


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _student_to_out(student: User) -> StudentOut:
    assignments = student.assignments or []
    finished_attempts = [
        att
        for a in assignments
        for att in (a.attempts or [])
        if att.status != "in_progress" and att.percentage is not None
    ]
    completed_assignments = sum(
        1 for a in assignments if any(att.status != "in_progress" for att in (a.attempts or []))
    )
    avg_pct = (
        round(sum(att.percentage for att in finished_attempts) / len(finished_attempts), 2)
        if finished_attempts
        else None
    )
    return StudentOut(
        id=student.id,
        name=student.name,
        email=student.email,
        phone=student.phone,
        role=student.role,
        is_active=student.is_active,
        created_at=_ensure_utc(student.created_at),
        assigned_count=len(assignments),
        completed_count=completed_assignments,
        average_percentage=avg_pct,
    )


def _quiz_to_summary(quiz: Quiz) -> QuizSummaryOut:
    questions = quiz.questions or []
    assignments = quiz.assignments or []
    completed_count = sum(
        1 for a in assignments if any(att.status != "in_progress" for att in (a.attempts or []))
    )
    pool_count = len(questions)
    raw_sections = quiz.sections or []
    if quiz.questions_to_ask:
        effective_count = min(quiz.questions_to_ask, pool_count)
    elif raw_sections:
        effective_count = compute_sections_effective_count(
            [s for s in raw_sections if isinstance(s, dict)], questions
        )
    else:
        effective_count = pool_count

    return QuizSummaryOut(
        id=quiz.id,
        title=quiz.title,
        description=quiz.description,
        duration_minutes=quiz.duration_minutes,
        passing_percentage=quiz.passing_percentage,
        max_violations=quiz.max_violations,
        shuffle_questions=quiz.shuffle_questions,
        show_answer=bool(quiz.show_answer),
        is_course_quiz=bool(getattr(quiz, "is_course_quiz", False)),
        questions_to_ask=quiz.questions_to_ask,
        effective_question_count=effective_count,
        max_attempts=quiz.max_attempts or 1,
        sections=[s for s in raw_sections if isinstance(s, dict)],
        question_count=pool_count,
        total_marks=round(sum(float(q.marks) for q in questions), 2),
        assigned_count=len(assignments),
        completed_count=completed_count,
        created_at=_ensure_utc(quiz.created_at),
    )


def _sync_coding_questions_to_bank(db: Session, admin_id: int, questions: List[Question]) -> None:
    """Automatically save newly created coding or SQL questions into the Question Bank."""
    for q in questions:
        if q.question_type not in {"coding", "sql"} or q.bank_item_id is not None:
            continue
        payload = q.payload or {}
        title = str(payload.get("title") or "").strip()
        default_subject = "SQL Coding" if q.question_type == "sql" else "Java Coding"
        topic = str(payload.get("topic") or default_subject).strip() or default_subject
        existing_candidates = (
            db.query(QuestionBankItem)
            .filter(
                QuestionBankItem.question_type == q.question_type,
                QuestionBankItem.prompt == q.prompt,
            )
            .all()
        )
        matched = next(
            (
                item
                for item in existing_candidates
                if str((item.payload or {}).get("title") or "").strip() == title
            ),
            None,
        )
        if matched is not None:
            q.bank_item_id = matched.id
            if payload.get("input_testcases") and not all(
                tc.get("expected") is not None
                for tc in (matched.payload or {}).get("input_testcases", [])
            ):
                matched.payload = payload
            continue

        bank_item = QuestionBankItem(
            subject=default_subject,
            topic=topic,
            question_type=q.question_type,
            prompt=q.prompt,
            marks=q.marks,
            payload=payload,
            created_by_id=admin_id,
        )
        db.add(bank_item)
        db.flush()
        q.bank_item_id = bank_item.id


def _build_attempt_result_row(
    assignment: QuizAssignment, attempt: Optional[QuizAttempt] = None
) -> AttemptResultRow:
    quiz = assignment.quiz
    student = assignment.student
    duration_seconds = None
    if attempt and attempt.started_at and attempt.submitted_at:
        started = _ensure_utc(attempt.started_at)
        submitted = _ensure_utc(attempt.submitted_at)
        duration_seconds = max(0, int((submitted - started).total_seconds()))

    return AttemptResultRow(
        row_key=f"{assignment.id}-{attempt.id if attempt else 'pending'}",
        assignment_id=assignment.id,
        attempt_id=attempt.id if attempt else None,
        attempt_number=attempt.attempt_number if attempt else None,
        max_attempts=quiz.max_attempts or 1,
        quiz_id=quiz.id,
        quiz_title=quiz.title,
        student_id=student.id,
        student_name=student.name,
        student_email=student.email,
        student_phone=student.phone,
        assignment_status=assignment.status,
        attempt_status=attempt.status if attempt else None,
        score=attempt.score if attempt else None,
        max_score=attempt.max_score if attempt else None,
        percentage=attempt.percentage if attempt else None,
        passed=attempt.passed if attempt else None,
        violation_count=attempt.violation_count if attempt else 0,
        started_at=_ensure_utc(attempt.started_at) if attempt else None,
        submitted_at=_ensure_utc(attempt.submitted_at) if attempt else None,
        duration_seconds=duration_seconds,
    )


def _expand_assignment_rows(assignments: List[QuizAssignment]) -> List[AttemptResultRow]:
    rows: List[AttemptResultRow] = []
    for a in assignments:
        attempts = sorted(a.attempts or [], key=lambda att: att.attempt_number, reverse=True)
        if not attempts:
            rows.append(_build_attempt_result_row(a, None))
        else:
            for att in attempts:
                rows.append(_build_attempt_result_row(a, att))
    return rows


def _summarize_result_rows(assignments: List[QuizAssignment], rows: List[AttemptResultRow]) -> dict:
    finished = [
        r
        for r in rows
        if r.attempt_status and r.attempt_status != "in_progress" and r.percentage is not None
    ]
    percentages = [r.percentage for r in finished if r.percentage is not None]
    passed_count = sum(1 for r in finished if r.passed)
    terminated_count = sum(1 for r in rows if r.attempt_status == "terminated_malpractice")
    total_violations = sum(r.violation_count for r in rows)

    return {
        "total_assigned": len(assignments),
        "completed_count": len(finished),
        "pending_count": sum(1 for a in assignments if not a.attempts),
        "in_progress_count": sum(
            1 for r in rows if r.attempt_status == "in_progress"
        ),
        "terminated_count": terminated_count,
        "average_percentage": round(sum(percentages) / len(percentages), 2) if percentages else None,
        "highest_percentage": max(percentages) if percentages else None,
        "lowest_percentage": min(percentages) if percentages else None,
        "pass_rate": round((passed_count / len(finished)) * 100, 2) if finished else None,
        "total_violations": total_violations,
    }


# ---------------- Dashboard Overview ----------------
@router.get("/overview")
def get_admin_overview(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student_count = db.query(func.count(User.id)).filter(User.role == "student").scalar() or 0
    quiz_count = db.query(func.count(Quiz.id)).scalar() or 0
    assignment_count = db.query(func.count(QuizAssignment.id)).scalar() or 0
    bank_count = db.query(func.count(QuestionBankItem.id)).scalar() or 0
    completed_attempts = (
        db.query(QuizAttempt)
        .filter(QuizAttempt.status != "in_progress")
        .all()
    )
    avg_score = (
        round(
            sum(a.percentage for a in completed_attempts if a.percentage is not None)
            / len(completed_attempts),
            2,
        )
        if completed_attempts
        else None
    )
    flagged_attempts = sum(1 for a in completed_attempts if a.violation_count > 0)

    recent_assignments = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz),
            selectinload(QuizAssignment.student),
            selectinload(QuizAssignment.attempts),
        )
        .order_by(QuizAssignment.assigned_at.desc())
        .limit(8)
        .all()
    )
    recent_rows = _expand_assignment_rows(recent_assignments)[:10]

    return {
        "stats": {
            "total_students": student_count,
            "total_quizzes": quiz_count,
            "total_assignments": assignment_count,
            "total_bank_questions": bank_count,
            "completed_attempts": len(completed_attempts),
            "average_percentage": avg_score,
            "flagged_attempts": flagged_attempts,
        },
        "recent_activity": recent_rows,
    }


# ---------------- Sample Templates ----------------
@router.get("/templates/questions.csv")
def download_csv_template(_: User = Depends(require_admin)):
    data = build_sample_csv_bytes()
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="quizportal_questions_template.csv"'
        },
    )


@router.get("/templates/questions.xlsx")
def download_xlsx_template(_: User = Depends(require_admin)):
    data = build_sample_xlsx_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="quizportal_questions_template.xlsx"'
        },
    )


@router.get("/templates/questions.docx")
def download_docx_template(_: User = Depends(require_admin)):
    data = build_sample_docx_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": 'attachment; filename="quizportal_questions_template.docx"'
        },
    )


# ---------------- Question Bank ----------------
def _load_admin_topic_order_maps(db: Session):
    rows = (
        db.query(PracticeTopicOrder)
        .filter(PracticeTopicOrder.question_type.in_(["coding", "sql"]))
        .order_by(PracticeTopicOrder.order_index.asc(), PracticeTopicOrder.id.asc())
        .all()
    )
    rank_map: dict[tuple[str, str], int] = {}
    lists_by_type: dict[str, List[str]] = {"coding": [], "sql": []}
    for row in rows:
        qt = row.question_type.lower()
        rank_map[(qt, row.topic_key.lower())] = int(row.order_index)
        if qt in lists_by_type:
            lists_by_type[qt].append(row.topic_name)
    return rank_map, lists_by_type


def _to_bank_item_out(item: QuestionBankItem) -> QuestionBankItemOut:
    return QuestionBankItemOut(
        id=item.id,
        subject=item.subject,
        topic=item.topic,
        question_type=item.question_type,
        prompt=item.prompt,
        marks=item.marks,
        is_practice=bool(item.is_practice),
        practice_order=int(getattr(item, "practice_order", 0) or 0),
        payload=item.payload,
        created_at=_ensure_utc(item.created_at),
    )


@router.get("/question-bank", response_model=QuestionBankListResponse)
def list_question_bank(
    subject: Optional[str] = Query(default=None),
    topic: Optional[str] = Query(default=None),
    topics: Optional[List[str]] = Query(default=None),
    question_type: Optional[str] = Query(default=None),
    difficulty: Optional[str] = Query(default=None),
    sort_by: Optional[str] = Query(default=None),
    is_practice: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None),
    page: Optional[int] = Query(default=None, ge=1),
    page_size: int = Query(default=50, ge=10, le=1000),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    all_meta = (
        db.query(
            QuestionBankItem.subject,
            QuestionBankItem.topic,
            QuestionBankItem.question_type,
        )
        .distinct()
        .all()
    )
    type_list = (
        [t.strip() for t in question_type.split(",") if t.strip()]
        if question_type and question_type.strip()
        else []
    )
    meta_by_type = [row for row in all_meta if not type_list or row[2] in type_list]
    subjects_list = sorted({row[0] for row in meta_by_type if row[0]})
    subj_lower = subject.strip().lower() if subject and subject.strip() else None
    topics_list = sorted(
        {
            row[1]
            for row in meta_by_type
            if row[1] and (subj_lower is None or (row[0] or "").strip().lower() == subj_lower)
        }
    )

    query = db.query(QuestionBankItem)
    if subj_lower:
        query = query.filter(func.lower(QuestionBankItem.subject) == subj_lower)
    topic_filters_lower = {
        t.strip().lower()
        for t in ([topic] if topic and topic.strip() else []) + list(topics or [])
        if t and t.strip()
    }
    if topic_filters_lower:
        query = query.filter(func.lower(QuestionBankItem.topic).in_(list(topic_filters_lower)))
    if type_list:
        if len(type_list) == 1:
            query = query.filter(QuestionBankItem.question_type == type_list[0])
        else:
            query = query.filter(QuestionBankItem.question_type.in_(type_list))
    if is_practice is not None:
        query = query.filter(QuestionBankItem.is_practice == is_practice)
    if search and search.strip():
        term = f"%{search.strip().lower()}%"
        query = query.filter(
            func.lower(QuestionBankItem.prompt).like(term)
            | func.lower(QuestionBankItem.subject).like(term)
            | func.lower(QuestionBankItem.topic).like(term)
        )

    diff_filter = difficulty.strip().lower() if difficulty and difficulty.strip() else None
    diff_sort_rank = {"easy": 0, "medium": 1, "hard": 2}

    ordered_query = query.order_by(
        QuestionBankItem.subject.asc(),
        QuestionBankItem.topic.asc(),
        QuestionBankItem.created_at.desc(),
    )

    admin_topic_ranks, admin_topic_lists = _load_admin_topic_order_maps(db)

    if diff_filter or sort_by == "difficulty":
        all_candidates = ordered_query.all()
        if diff_filter:
            filtered_candidates = []
            for row in all_candidates:
                if row.question_type not in ("coding", "sql"):
                    continue
                row_diff = str((row.payload or {}).get("difficulty") or "Medium").strip().lower()
                if row_diff == diff_filter:
                    filtered_candidates.append(row)
            all_candidates = filtered_candidates

        if sort_by == "difficulty":
            all_candidates.sort(
                key=lambda row: (
                    diff_sort_rank.get(
                        str((row.payload or {}).get("difficulty") or "Medium").strip().lower(),
                        3,
                    )
                    if row.question_type in ("coding", "sql")
                    else 4,
                    (row.subject or "").lower(),
                    (
                        0
                        if (row.question_type.lower(), (row.topic or "").strip().lower())
                        in admin_topic_ranks
                        else 1
                    ),
                    admin_topic_ranks.get(
                        (row.question_type.lower(), (row.topic or "").strip().lower()),
                        0,
                    ),
                    (row.topic or "").lower(),
                    0 if int(getattr(row, "practice_order", 0) or 0) > 0 else 1,
                    int(getattr(row, "practice_order", 0) or 0)
                    if int(getattr(row, "practice_order", 0) or 0) > 0
                    else row.id,
                    row.id,
                )
            )

        total_count = len(all_candidates)
        total_pages = None
        if page is not None:
            total_pages = max(1, (total_count + page_size - 1) // page_size)
            safe_page = min(page, total_pages)
            start = (safe_page - 1) * page_size
            items = all_candidates[start : start + page_size]
            resp_page = safe_page
        else:
            items = all_candidates
            resp_page = None
    else:
        total_count = query.count()
        total_pages = None
        if page is not None:
            total_pages = max(1, (total_count + page_size - 1) // page_size)
            safe_page = min(page, total_pages)
            items = ordered_query.offset((safe_page - 1) * page_size).limit(page_size).all()
            resp_page = safe_page
        else:
            items = ordered_query.all()
            resp_page = None

    grouped_map: dict[str, dict[str, List[QuestionBankItemOut]]] = defaultdict(lambda: defaultdict(list))
    out_items: List[QuestionBankItemOut] = []
    for item in items:
        item_out = _to_bank_item_out(item)
        out_items.append(item_out)
        grouped_map[item.subject][item.topic].append(item_out)

    groups: List[QuestionBankSubjectGroup] = []
    for subj_name in sorted(grouped_map.keys(), key=str.lower):
        topic_map = grouped_map[subj_name]
        topic_groups: List[QuestionBankTopicGroup] = []
        subj_total = 0
        for topic_name in sorted(topic_map.keys(), key=str.lower):
            t_items = topic_map[topic_name]
            subj_total += len(t_items)
            topic_groups.append(
                QuestionBankTopicGroup(
                    topic=topic_name,
                    count=len(t_items),
                    items=t_items,
                )
            )
        groups.append(
            QuestionBankSubjectGroup(
                subject=subj_name,
                total_count=subj_total,
                topics=topic_groups,
            )
        )

    return QuestionBankListResponse(
        total_count=total_count,
        page=resp_page,
        page_size=page_size if resp_page is not None else None,
        total_pages=total_pages,
        subjects=subjects_list,
        topics=topics_list,
        practice_topic_orders=admin_topic_lists,
        groups=groups,
        items=out_items,
    )


@router.get("/question-bank/practice-topic-order")
def get_practice_topic_orders(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Return ordered list of coding and SQL topics (with Easy/Medium/Hard counts) for admin reordering."""
    rank_map, _ = _load_admin_topic_order_maps(db)
    items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type.in_(["coding", "sql"]))
        .all()
    )

    stats: dict[str, dict[str, dict]] = {"coding": {}, "sql": {}}
    for item in items:
        qt = (item.question_type or "").lower()
        if qt not in stats:
            continue
        p = item.payload or {}
        topic_name = (str(item.topic or p.get("topic") or "General").strip()) or "General"
        t_key = topic_name.lower()
        if t_key not in stats[qt]:
            stats[qt][t_key] = {
                "topic": topic_name,
                "total": 0,
                "easy": 0,
                "medium": 0,
                "hard": 0,
            }
        bucket = stats[qt][t_key]
        bucket["total"] += 1
        diff = str(p.get("difficulty") or "Medium").strip().capitalize()
        if diff == "Easy":
            bucket["easy"] += 1
        elif diff == "Hard":
            bucket["hard"] += 1
        else:
            bucket["medium"] += 1

    result = {}
    for qt in ("coding", "sql"):
        entries = list(stats[qt].values())
        entries.sort(
            key=lambda e: (
                0 if (qt, e["topic"].lower()) in rank_map else 1,
                rank_map.get((qt, e["topic"].lower()), 0),
                e["topic"].lower(),
            )
        )
        result[qt] = entries
    return result


@router.post("/question-bank/practice-topic-order", response_model=PracticeTopicOrderOut)
def update_practice_topic_order(
    payload: PracticeTopicOrderUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Persist custom display/navigation order of coding or SQL practice topics for students."""
    qt = payload.question_type
    seen_keys: set[str] = set()
    cleaned: List[str] = []
    for raw in payload.ordered_topics:
        name = str(raw or "").strip()
        key = name.lower()
        if name and key not in seen_keys:
            seen_keys.add(key)
            cleaned.append(name)

    db.query(PracticeTopicOrder).filter(PracticeTopicOrder.question_type == qt).delete(
        synchronize_session=False
    )
    for idx, topic_name in enumerate(cleaned, start=1):
        db.add(
            PracticeTopicOrder(
                question_type=qt,
                topic_key=topic_name.lower(),
                topic_name=topic_name,
                order_index=idx,
            )
        )
    db.commit()
    return PracticeTopicOrderOut(question_type=qt, ordered_topics=cleaned)


@router.post("/question-bank", response_model=QuestionBankItemOut, status_code=status.HTTP_201_CREATED)
def create_bank_item(
    payload: QuestionBankItemCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = QuestionBankItem(
        subject=payload.subject,
        topic=payload.topic,
        question_type=payload.question_type,
        prompt=payload.prompt,
        marks=payload.marks,
        is_practice=bool(payload.is_practice),
        payload=payload.payload,
        created_by_id=admin.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _to_bank_item_out(item)


@router.get("/question-bank/{item_id}", response_model=QuestionBankItemOut)
def get_bank_item(
    item_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionBankItem, item_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question bank item not found.")
    return _to_bank_item_out(item)


@router.patch("/question-bank/{item_id}", response_model=QuestionBankItemOut)
def update_bank_item(
    item_id: int,
    payload: QuestionBankItemUpdate,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionBankItem, item_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question bank item not found.")

    if payload.subject is not None:
        item.subject = payload.subject
    if payload.topic is not None:
        item.topic = payload.topic
    if payload.prompt is not None:
        item.prompt = payload.prompt
    if payload.marks is not None:
        item.marks = payload.marks
    if payload.is_practice is not None:
        item.is_practice = bool(payload.is_practice)

    target_type = payload.question_type if payload.question_type is not None else item.question_type
    if payload.payload is not None or payload.question_type is not None:
        raw_payload = dict(payload.payload if payload.payload is not None else (item.payload or {}))
        if payload.explanation is not None:
            raw_payload["explanation"] = payload.explanation.strip()
        try:
            normalized = validate_and_normalize_question_payload(target_type, raw_payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        item.question_type = target_type
        item.payload = normalized
    elif payload.explanation is not None:
        updated_payload = dict(item.payload or {})
        updated_payload["explanation"] = payload.explanation.strip()
        item.payload = updated_payload

    db.commit()
    db.refresh(item)
    return _to_bank_item_out(item)


@router.post("/question-bank/practice-order", response_model=PracticeOrderUpdateResponse)
def update_practice_question_order(
    payload: PracticeOrderUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Persist custom Easy/Medium/Hard practice order for a list of question bank IDs."""
    seen: set[int] = set()
    ordered_ids: List[int] = []
    for raw_id in payload.ordered_ids:
        qid = int(raw_id)
        if qid > 0 and qid not in seen:
            seen.add(qid)
            ordered_ids.append(qid)

    if not ordered_ids:
        return PracticeOrderUpdateResponse(updated_count=0, ordered_ids=[])

    rows = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id.in_(ordered_ids))
        .all()
    )
    by_id = {row.id: row for row in rows}

    updated = 0
    for idx, qid in enumerate(ordered_ids, start=1):
        row = by_id.get(qid)
        if row is not None:
            row.practice_order = idx
            updated += 1

    db.commit()
    return PracticeOrderUpdateResponse(updated_count=updated, ordered_ids=ordered_ids)


@router.post("/question-bank/bulk-delete", response_model=BulkDeleteBankResponse)
def bulk_delete_bank_items(
    payload: BulkDeleteBankRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    ids = sorted({int(item_id) for item_id in payload.item_ids if int(item_id) > 0})
    if not ids:
        return BulkDeleteBankResponse(deleted_count=0)

    db.query(Question).filter(Question.bank_item_id.in_(ids)).update(
        {"bank_item_id": None}, synchronize_session=False
    )
    db.query(CodingPracticeProgress).filter(
        CodingPracticeProgress.bank_item_id.in_(ids)
    ).delete(synchronize_session=False)
    db.query(ObjectivePracticeProgress).filter(
        ObjectivePracticeProgress.bank_item_id.in_(ids)
    ).delete(synchronize_session=False)
    deleted_count = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.id.in_(ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return BulkDeleteBankResponse(deleted_count=int(deleted_count or 0))


@router.post("/question-bank/upload", response_model=BulkUploadBankResponse, status_code=status.HTTP_201_CREATED)
async def upload_questions_to_bank(
    file: UploadFile = File(...),
    default_subject: str = Form("General"),
    default_topic: str = Form("General"),
    default_is_practice: bool = Form(True),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    content = await file.read()
    parsed, errors = parse_questions_file(
        content=content,
        filename=file.filename or "",
        default_subject=default_subject.strip() or "General",
        default_topic=default_topic.strip() or "General",
        default_is_practice=bool(default_is_practice),
    )
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=" | ".join(errors[:10]),
        )

    created_items: List[QuestionBankItem] = []
    for row in parsed:
        item = QuestionBankItem(
            subject=row["subject"],
            topic=row["topic"],
            question_type=row["question_type"],
            prompt=row["prompt"],
            marks=row["marks"],
            is_practice=bool(row.get("is_practice", True)),
            payload=row["payload"],
            created_by_id=admin.id,
        )
        db.add(item)
        created_items.append(item)

    db.commit()
    for item in created_items:
        db.refresh(item)

    return BulkUploadBankResponse(
        imported_count=len(created_items),
        items=[_to_bank_item_out(item) for item in created_items],
    )


@router.delete("/question-bank/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_bank_item(
    item_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionBankItem, item_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question bank item not found.")
    db.delete(item)
    db.commit()


@router.post("/questions/parse-upload", response_model=ParseUploadQuestionsResponse)
async def parse_upload_questions_for_quiz(
    file: UploadFile = File(...),
    default_subject: str = Form("General"),
    default_topic: str = Form("General"),
    save_to_bank: bool = Form(False),
    auto_save_coding: bool = Form(True),
    default_is_practice: bool = Form(True),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    content = await file.read()
    parsed, errors = parse_questions_file(
        content=content,
        filename=file.filename or "",
        default_subject=default_subject.strip() or "General",
        default_topic=default_topic.strip() or "General",
        default_is_practice=bool(default_is_practice),
    )
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=" | ".join(errors[:10]),
        )

    previews: List[ParsedQuestionPreview] = []
    saved_count = 0
    for row in parsed:
        bank_id = None
        if save_to_bank or (auto_save_coding and row["question_type"] in {"coding", "sql"}):
            existing_id = None
            if row["question_type"] in {"coding", "sql"}:
                title = str((row["payload"] or {}).get("title") or "").strip()
                candidates = (
                    db.query(QuestionBankItem)
                    .filter(
                        QuestionBankItem.question_type == row["question_type"],
                        QuestionBankItem.prompt == row["prompt"],
                    )
                    .all()
                )
                matched = next(
                    (
                        item
                        for item in candidates
                        if str((item.payload or {}).get("title") or "").strip() == title
                    ),
                    None,
                )
                if matched:
                    existing_id = matched.id

            if existing_id is not None:
                bank_id = existing_id
            else:
                obj = QuestionBankItem(
                    subject=row["subject"],
                    topic=row["topic"],
                    question_type=row["question_type"],
                    prompt=row["prompt"],
                    marks=row["marks"],
                    is_practice=bool(row.get("is_practice", True)),
                    payload=row["payload"],
                    created_by_id=admin.id,
                )
                db.add(obj)
                db.flush()
                bank_id = obj.id
                saved_count += 1
        previews.append(ParsedQuestionPreview(**row, bank_item_id=bank_id))

    if saved_count > 0:
        db.commit()

    return ParseUploadQuestionsResponse(
        count=len(previews),
        saved_to_bank_count=saved_count,
        questions=previews,
    )


# ---------------- Student Management ----------------
@router.get("/students", response_model=List[StudentOut])
def list_students(
    search: Optional[str] = Query(default=None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = (
        db.query(User)
        .options(selectinload(User.assignments).selectinload(QuizAssignment.attempts))
        .filter(User.role == "student")
    )
    if search and search.strip():
        term = f"%{search.strip().lower()}%"
        query = query.filter(
            func.lower(User.name).like(term)
            | func.lower(User.email).like(term)
            | func.lower(func.coalesce(User.phone, "")).like(term)
        )
    students = query.order_by(User.created_at.desc()).all()
    return [_student_to_out(s) for s in students]


@router.post("/students", response_model=StudentCreatedResponse, status_code=status.HTTP_201_CREATED)
def create_student(
    payload: StudentCreate,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    normalized_email = payload.email.strip().lower()
    existing = db.query(User).filter(func.lower(User.email) == normalized_email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with this email address already exists.",
        )

    raw_password = payload.password if payload.password else generate_temp_password()
    student = User(
        name=payload.name,
        email=normalized_email,
        phone=payload.phone,
        role="student",
        password_hash=hash_password(raw_password),
        is_active=True,
    )
    db.add(student)
    db.commit()
    db.refresh(student)

    return StudentCreatedResponse(
        student=_student_to_out(student),
        initial_password=raw_password,
    )


@router.patch("/students/{student_id}", response_model=StudentOut)
def update_student(
    student_id: int,
    payload: StudentUpdate,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = (
        db.query(User)
        .options(selectinload(User.assignments).selectinload(QuizAssignment.attempts))
        .filter(User.id == student_id, User.role == "student")
        .first()
    )
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    if payload.email is not None:
        normalized_email = payload.email.strip().lower()
        conflict = (
            db.query(User)
            .filter(func.lower(User.email) == normalized_email, User.id != student_id)
            .first()
        )
        if conflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already in use.")
        student.email = normalized_email

    if payload.name is not None:
        student.name = payload.name.strip()
    if payload.phone is not None:
        student.phone = payload.phone.strip()
    if payload.is_active is not None:
        student.is_active = payload.is_active

    db.commit()
    db.refresh(student)
    return _student_to_out(student)


@router.post("/students/{student_id}/reset-password", response_model=StudentPasswordResetResponse)
def reset_student_password(
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = db.query(User).filter(User.id == student_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    new_password = generate_temp_password()
    student.password_hash = hash_password(new_password)
    db.commit()
    return StudentPasswordResetResponse(
        student_id=student.id,
        email=student.email,
        new_password=new_password,
    )


@router.delete("/students/{student_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_student(
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = db.query(User).filter(User.id == student_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")
    db.delete(student)
    db.commit()


# ---------------- Quiz Management ----------------
@router.get("/quizzes", response_model=List[QuizSummaryOut])
def list_quizzes(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quizzes = (
        db.query(Quiz)
        .options(
            selectinload(Quiz.questions),
            selectinload(Quiz.assignments).selectinload(QuizAssignment.attempts),
        )
        .order_by(Quiz.created_at.desc())
        .all()
    )
    return [_quiz_to_summary(q) for q in quizzes]


@router.post("/quizzes", response_model=QuizDetailOut, status_code=status.HTTP_201_CREATED)
def create_quiz(
    payload: QuizCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sections_data = [sec.model_dump() for sec in (payload.sections or [])]
    if sections_data:
        sec_errors = validate_sections_capacity(
            sections_data,
            [{"question_type": q.question_type, "section_id": q.section_id} for q in payload.questions],
        )
        if sec_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=" | ".join(sec_errors),
            )
    quiz = Quiz(
        title=payload.title,
        description=(payload.description or "").strip(),
        duration_minutes=payload.duration_minutes,
        passing_percentage=payload.passing_percentage,
        max_violations=payload.max_violations,
        shuffle_questions=payload.shuffle_questions,
        show_answer=payload.show_answer,
        is_course_quiz=bool(payload.is_course_quiz),
        questions_to_ask=payload.questions_to_ask,
        max_attempts=payload.max_attempts,
        sections=sections_data,
        created_by_id=admin.id,
    )
    for idx, q_in in enumerate(payload.questions):
        quiz.questions.append(
            Question(
                order_index=idx,
                bank_item_id=q_in.bank_item_id,
                section_id=q_in.section_id,
                question_type=q_in.question_type,
                prompt=q_in.prompt,
                marks=q_in.marks,
                payload=q_in.payload,
            )
        )
    db.add(quiz)
    db.flush()
    _sync_coding_questions_to_bank(db, admin.id, quiz.questions)
    db.commit()
    db.refresh(quiz)

    summary = _quiz_to_summary(quiz)
    return QuizDetailOut(
        **summary.model_dump(),
        questions=[QuestionOut.model_validate(q) for q in quiz.questions],
    )


@router.get("/quizzes/{quiz_id}", response_model=QuizDetailOut)
def get_quiz_detail(
    quiz_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quiz = (
        db.query(Quiz)
        .options(
            selectinload(Quiz.questions),
            selectinload(Quiz.assignments).selectinload(QuizAssignment.attempts),
        )
        .filter(Quiz.id == quiz_id)
        .first()
    )
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")

    summary = _quiz_to_summary(quiz)
    return QuizDetailOut(
        **summary.model_dump(),
        questions=[QuestionOut.model_validate(q) for q in quiz.questions],
    )


@router.put("/quizzes/{quiz_id}", response_model=QuizDetailOut)
def update_quiz(
    quiz_id: int,
    payload: QuizUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quiz = (
        db.query(Quiz)
        .options(
            selectinload(Quiz.questions),
            selectinload(Quiz.assignments).selectinload(QuizAssignment.attempts),
        )
        .filter(Quiz.id == quiz_id)
        .first()
    )
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")

    has_attempts = any(bool(a.attempts) for a in quiz.assignments)
    should_replace_questions = payload.questions is not None
    if payload.questions is not None and has_attempts:
        existing_sigs = [
            (q.question_type, q.prompt.strip(), float(q.marks), q.payload, q.bank_item_id)
            for q in sorted(quiz.questions, key=lambda item: item.order_index)
        ]
        incoming_sigs = [
            (q_in.question_type, q_in.prompt.strip(), float(q_in.marks), q_in.payload, q_in.bank_item_id)
            for q_in in payload.questions
        ]
        if existing_sigs == incoming_sigs:
            should_replace_questions = False
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot modify or replace questions after students have already started or completed this quiz.",
            )

    effective_pool_size = len(payload.questions) if should_replace_questions else len(quiz.questions)
    if "questions_to_ask" in payload.model_fields_set:
        if payload.questions_to_ask is not None and payload.questions_to_ask > effective_pool_size:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Questions to ask ({payload.questions_to_ask}) cannot exceed pool size ({effective_pool_size}).",
            )
        quiz.questions_to_ask = payload.questions_to_ask

    if payload.title is not None:
        quiz.title = payload.title.strip()
    if payload.description is not None:
        quiz.description = payload.description.strip()
    if payload.duration_minutes is not None:
        quiz.duration_minutes = payload.duration_minutes
    if payload.passing_percentage is not None:
        quiz.passing_percentage = payload.passing_percentage
    if payload.max_violations is not None:
        quiz.max_violations = payload.max_violations
    if payload.shuffle_questions is not None:
        quiz.shuffle_questions = payload.shuffle_questions
    if payload.show_answer is not None:
        quiz.show_answer = payload.show_answer
    if payload.is_course_quiz is not None:
        quiz.is_course_quiz = payload.is_course_quiz
    if payload.max_attempts is not None:
        quiz.max_attempts = payload.max_attempts
    if payload.sections is not None:
        quiz.sections = [sec.model_dump() for sec in payload.sections]

    active_sections = quiz.sections or []
    active_questions_for_check = (
        [{"question_type": q.question_type, "section_id": q.section_id} for q in payload.questions]
        if should_replace_questions
        else quiz.questions
    )
    if active_sections:
        sec_errors = validate_sections_capacity(active_sections, active_questions_for_check)
        if sec_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=" | ".join(sec_errors),
            )

    if should_replace_questions:
        quiz.questions.clear()
        db.flush()
        for idx, q_in in enumerate(payload.questions):
            quiz.questions.append(
                Question(
                    order_index=idx,
                    bank_item_id=q_in.bank_item_id,
                    section_id=q_in.section_id,
                    question_type=q_in.question_type,
                    prompt=q_in.prompt,
                    marks=q_in.marks,
                    payload=q_in.payload,
                )
            )
        db.flush()
        _sync_coding_questions_to_bank(db, admin.id, quiz.questions)

    db.commit()
    db.refresh(quiz)
    summary = _quiz_to_summary(quiz)
    return QuizDetailOut(
        **summary.model_dump(),
        questions=[QuestionOut.model_validate(q) for q in quiz.questions],
    )


@router.delete("/quizzes/{quiz_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_quiz(
    quiz_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")
    db.delete(quiz)
    db.commit()


# ---------------- Quiz Assignments ----------------
@router.post("/quizzes/{quiz_id}/assign", response_model=AssignQuizResponse)
def assign_quiz_to_students(
    quiz_id: int,
    payload: AssignQuizRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")

    unique_ids = list(dict.fromkeys(payload.student_ids))
    students = (
        db.query(User)
        .filter(User.id.in_(unique_ids), User.role == "student")
        .all()
    )
    student_map = {s.id: s for s in students}
    missing = [sid for sid in unique_ids if sid not in student_map]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Students not found: {missing}",
        )

    existing_assignments = (
        db.query(QuizAssignment)
        .filter(QuizAssignment.quiz_id == quiz_id, QuizAssignment.student_id.in_(unique_ids))
        .all()
    )
    existing_student_ids = {a.student_id for a in existing_assignments}

    created_assignments: List[QuizAssignment] = []
    for sid in unique_ids:
        if sid in existing_student_ids:
            continue
        assignment = QuizAssignment(
            quiz_id=quiz_id,
            student_id=sid,
            assigned_by_id=admin.id,
            due_at=payload.due_at,
            status="pending",
        )
        db.add(assignment)
        created_assignments.append(assignment)

    db.commit()
    for a in created_assignments:
        db.refresh(a)

    return AssignQuizResponse(
        created=[
            AssignmentOut(
                id=a.id,
                quiz_id=quiz.id,
                quiz_title=quiz.title,
                student_id=a.student_id,
                student_name=student_map[a.student_id].name,
                student_email=student_map[a.student_id].email,
                status=a.status,
                due_at=_ensure_utc(a.due_at),
                assigned_at=_ensure_utc(a.assigned_at),
            )
            for a in created_assignments
        ],
        already_assigned_student_ids=[sid for sid in unique_ids if sid in existing_student_ids],
    )


@router.get("/assignments", response_model=List[AssignmentOut])
def list_assignments(
    quiz_id: Optional[int] = Query(default=None),
    student_id: Optional[int] = Query(default=None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(QuizAssignment).options(
        selectinload(QuizAssignment.quiz),
        selectinload(QuizAssignment.student),
    )
    if quiz_id is not None:
        query = query.filter(QuizAssignment.quiz_id == quiz_id)
    if student_id is not None:
        query = query.filter(QuizAssignment.student_id == student_id)

    items = query.order_by(QuizAssignment.assigned_at.desc()).all()
    return [
        AssignmentOut(
            id=a.id,
            quiz_id=a.quiz_id,
            quiz_title=a.quiz.title,
            student_id=a.student_id,
            student_name=a.student.name,
            student_email=a.student.email,
            status=a.status,
            due_at=_ensure_utc(a.due_at),
            assigned_at=_ensure_utc(a.assigned_at),
        )
        for a in items
    ]


@router.delete("/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_assignment(
    assignment_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    assignment = db.query(QuizAssignment).filter(QuizAssignment.id == assignment_id).first()
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found.")
    db.delete(assignment)
    db.commit()


# ---------------- Results Views ----------------
@router.get("/results/quiz/{quiz_id}", response_model=QuizResultsResponse)
def get_quiz_results(
    quiz_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quiz = (
        db.query(Quiz)
        .options(
            selectinload(Quiz.questions),
            selectinload(Quiz.assignments).selectinload(QuizAssignment.student),
            selectinload(Quiz.assignments).selectinload(QuizAssignment.attempts),
        )
        .filter(Quiz.id == quiz_id)
        .first()
    )
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")

    sorted_assignments = sorted(quiz.assignments, key=lambda x: x.assigned_at, reverse=True)
    rows = _expand_assignment_rows(sorted_assignments)
    return QuizResultsResponse(
        quiz=_quiz_to_summary(quiz),
        summary=_summarize_result_rows(sorted_assignments, rows),
        results=rows,
    )


@router.get("/results/student/{student_id}", response_model=StudentResultsResponse)
def get_student_results(
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = (
        db.query(User)
        .options(
            selectinload(User.assignments).selectinload(QuizAssignment.quiz),
            selectinload(User.assignments).selectinload(QuizAssignment.attempts),
        )
        .filter(User.id == student_id, User.role == "student")
        .first()
    )
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    sorted_assignments = sorted(student.assignments, key=lambda x: x.assigned_at, reverse=True)
    rows = _expand_assignment_rows(sorted_assignments)
    return StudentResultsResponse(
        student=_student_to_out(student),
        summary=_summarize_result_rows(sorted_assignments, rows),
        results=rows,
    )


@router.get("/results/attempt/{attempt_id}", response_model=AttemptDetailOut)
def get_attempt_detail(
    attempt_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    attempt = (
        db.query(QuizAttempt)
        .options(
            selectinload(QuizAttempt.quiz),
            selectinload(QuizAttempt.student),
            selectinload(QuizAttempt.violations),
        )
        .filter(QuizAttempt.id == attempt_id)
        .first()
    )
    if not attempt:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found.")

    return AttemptDetailOut(
        attempt_id=attempt.id,
        attempt_number=attempt.attempt_number or 1,
        max_attempts=attempt.quiz.max_attempts or 1,
        quiz_id=attempt.quiz_id,
        quiz_title=attempt.quiz.title,
        student_id=attempt.student_id,
        student_name=attempt.student.name,
        student_email=attempt.student.email,
        student_phone=attempt.student.phone,
        status=attempt.status,
        score=attempt.score,
        max_score=attempt.max_score,
        percentage=attempt.percentage,
        passed=attempt.passed,
        violation_count=attempt.violation_count,
        max_violations=attempt.quiz.max_violations,
        started_at=_ensure_utc(attempt.started_at),
        submitted_at=_ensure_utc(attempt.submitted_at),
        graded_details=attempt.graded_details or [],
        violations=[ViolationLogOut.model_validate(v) for v in attempt.violations],
    )
