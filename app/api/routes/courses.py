from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_admin, require_student
from app.api.routes.student import _serialize_assignment_out
from app.db.session import get_db
from app.models.entities import (
    Course,
    CourseCompletion,
    CourseSubtopic,
    CourseTopic,
    CourseUnitProgress,
    QuestionBankItem,
    Quiz,
    QuizAssignment,
    QuizAttempt,
    User,
)
from app.schemas.courses import (
    CourseCompletionToggleRequest,
    CourseCreateRequest,
    CourseDetailOut,
    CourseProgressResponse,
    CourseReorderRequest,
    CourseSubtopicOut,
    CourseSummaryOut,
    CourseTopicOut,
    CourseUnitQuizSummaryOut,
    CourseUpdateRequest,
    ParsedBlocksDocOut,
    SubtopicCreateRequest,
    SubtopicUpdateRequest,
    TopicCreateRequest,
    TopicUpdateRequest,
    UnitCompletionToggleRequest,
)
from app.schemas.student import StudentAssignmentOut
from app.services.course_doc_import import (
    build_course_blocks_sample_docx_bytes,
    parse_content_blocks_document,
)
from app.services.grading import build_student_question_view
from app.services.sections import compute_sections_effective_count

router = APIRouter(tags=["Courses & LMS"])


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hydrate_attached_questions(
    raw_questions: List[Dict[str, Any]],
    bank_map: Dict[int, QuestionBankItem],
    for_student: bool = False,
) -> List[Dict[str, Any]]:
    hydrated: List[Dict[str, Any]] = []
    for idx, raw in enumerate(raw_questions or []):
        if not isinstance(raw, dict):
            continue
        q_entry = dict(raw)
        bank_id = q_entry.get("bank_item_id")
        if bank_id is not None and int(bank_id) in bank_map:
            bitem = bank_map[int(bank_id)]
            if for_student and bitem.question_type in {"coding", "sql"}:
                view = build_student_question_view(bitem, section_id_override=None, include_instant_key=False)
                q_entry.update(
                    {
                        "question_type": bitem.question_type,
                        "prompt": bitem.prompt,
                        "marks": float(bitem.marks),
                        "subject": bitem.subject,
                        "topic": bitem.topic,
                        "payload": view.get("payload") or {},
                    }
                )
            else:
                q_entry.update(
                    {
                        "question_type": bitem.question_type,
                        "prompt": bitem.prompt,
                        "marks": float(bitem.marks),
                        "subject": bitem.subject,
                        "topic": bitem.topic,
                        "payload": dict(bitem.payload or {}),
                    }
                )
        elif for_student and q_entry.get("question_type") in {"coding", "sql"}:
            # Normalize manual coding/sql payloads so CodingExamWorkspace & SqlExamWorkspace can run directly
            payload = dict(q_entry.get("payload") or {})
            if "test_cases" not in payload and "input_testcases" in payload:
                payload["test_cases"] = [
                    {
                        "label": tc.get("label") or f"Case {i + 1}",
                        "input": tc.get("input") or {},
                        "expected": tc.get("expected"),
                        "seed_sql": tc.get("seed_sql") or tc.get("seedSql") or "",
                        "use_predefined_seed": bool(tc.get("use_predefined_seed", False)),
                        "schema_sql": tc.get("schema_sql") or tc.get("schemaSql") or "",
                        "is_sample": bool(tc.get("is_sample", i < 2)),
                    }
                    for i, tc in enumerate(payload.get("input_testcases") or [])
                ]
            if "reference_solution" not in payload and payload.get("solution"):
                payload["reference_solution"] = payload.get("solution")
            q_entry["payload"] = payload

        q_entry.setdefault("id", f"q_{idx + 1}")
        hydrated.append(q_entry)
    return hydrated


def _collect_bank_ids_from_course(course: Course) -> List[int]:
    ids: List[int] = []
    for topic in course.topics or []:
        for q in topic.attached_questions or []:
            if isinstance(q, dict) and q.get("bank_item_id") is not None:
                ids.append(int(q["bank_item_id"]))
        for sub in topic.subtopics or []:
            for q in sub.attached_questions or []:
                if isinstance(q, dict) and q.get("bank_item_id") is not None:
                    ids.append(int(q["bank_item_id"]))
    return list({bid for bid in ids})


def _clean_str_list(items: Optional[List[str]]) -> List[str]:
    return [str(s).strip() for s in (items or []) if str(s or "").strip()]


def _collect_quiz_ids_from_course(course: Course) -> List[int]:
    qids: List[int] = []
    for topic in course.topics or []:
        if getattr(topic, "quiz_id", None) is not None:
            qids.append(int(topic.quiz_id))
        for sub in topic.subtopics or []:
            if getattr(sub, "quiz_id", None) is not None:
                qids.append(int(sub.quiz_id))
    return list({qid for qid in qids})


def _serialize_unit_quiz(
    quiz: Optional[Quiz],
    assignment: Optional[QuizAssignment] = None,
) -> Optional[CourseUnitQuizSummaryOut]:
    if not quiz:
        return None
    questions = list(quiz.questions or [])
    pool_count = len(questions)
    raw_sections = [s for s in (quiz.sections or []) if isinstance(s, dict)]
    if quiz.questions_to_ask:
        effective_count = min(quiz.questions_to_ask, pool_count)
    elif raw_sections:
        effective_count = compute_sections_effective_count(raw_sections, questions)
    else:
        effective_count = pool_count

    max_attempts = quiz.max_attempts or 1
    attempts = sorted(assignment.attempts or [], key=lambda att: att.attempt_number) if assignment else []
    in_progress_att = next((att for att in attempts if att.status == "in_progress"), None)
    finished_atts = [att for att in attempts if att.status != "in_progress"]
    attempts_used = len(finished_atts)
    latest_finished = finished_atts[-1] if finished_atts else None
    can_start_new = bool(in_progress_att is not None or attempts_used < max_attempts)

    return CourseUnitQuizSummaryOut(
        id=quiz.id,
        title=quiz.title,
        description=quiz.description,
        duration_minutes=quiz.duration_minutes,
        passing_percentage=float(quiz.passing_percentage),
        max_violations=quiz.max_violations,
        show_answer=bool(quiz.show_answer),
        questions_to_ask=quiz.questions_to_ask,
        effective_question_count=effective_count,
        question_count=pool_count,
        max_attempts=max_attempts,
        total_marks=round(sum(float(q.marks) for q in questions), 2),
        student_assignment_id=assignment.id if assignment else None,
        attempts_used=attempts_used,
        has_in_progress_attempt=in_progress_att is not None,
        can_start_new_attempt=can_start_new,
        latest_attempt_id=(in_progress_att.id if in_progress_att else (latest_finished.id if latest_finished else None)),
        latest_percentage=latest_finished.percentage if latest_finished else None,
        latest_passed=latest_finished.passed if latest_finished else None,
    )


def _compute_course_stats(
    course: Course,
    unit_progress_map: Optional[Dict[Tuple[str, int], CourseUnitProgress]] = None,
    course_completion: Optional[CourseCompletion] = None,
    only_published_topics: bool = False,
) -> Dict[str, Any]:
    raw_topics = course.topics or []
    topics = [t for t in raw_topics if t.is_published] if only_published_topics else raw_topics
    subtopics_count = sum(len(t.subtopics or []) for t in topics)
    blocks_count = sum(len(t.content_blocks or []) for t in topics) + sum(
        len(s.content_blocks or []) for t in topics for s in (t.subtopics or [])
    )
    questions_count = sum(
        len(t.quiz.questions or []) if getattr(t, "quiz", None) else len(t.attached_questions or [])
        for t in topics
    ) + sum(
        len(s.quiz.questions or []) if getattr(s, "quiz", None) else len(s.attached_questions or [])
        for t in topics
        for s in (t.subtopics or [])
    )

    total_units = len(topics) + subtopics_count
    completed_units = 0
    if unit_progress_map:
        for t in topics:
            up = unit_progress_map.get(("topic", t.id))
            if up and up.is_completed:
                completed_units += 1
            for s in t.subtopics or []:
                sp = unit_progress_map.get(("subtopic", s.id))
                if sp and sp.is_completed:
                    completed_units += 1

    is_course_completed = bool(course_completion and course_completion.is_completed)
    if is_course_completed:
        progress_pct = 100.0
    elif total_units > 0:
        progress_pct = round((completed_units / total_units) * 100.0, 1)
    else:
        progress_pct = 0.0

    return {
        "topics_count": len(topics),
        "subtopics_count": subtopics_count,
        "blocks_count": blocks_count,
        "questions_count": questions_count,
        "completed_units": completed_units,
        "total_units": total_units,
        "progress_percentage": progress_pct,
        "is_completed": is_course_completed,
        "completed_at": _ensure_utc(course_completion.completed_at) if (course_completion and is_course_completed) else None,
    }


def _build_course_summary(
    course: Course,
    unit_progress_map: Optional[Dict[Tuple[str, int], CourseUnitProgress]] = None,
    course_completion: Optional[CourseCompletion] = None,
    only_published_topics: bool = False,
) -> CourseSummaryOut:
    stats = _compute_course_stats(
        course,
        unit_progress_map,
        course_completion,
        only_published_topics=only_published_topics,
    )
    return CourseSummaryOut(
        id=course.id,
        title=course.title,
        subtitle=course.subtitle,
        description=course.description,
        thumbnail_url=course.thumbnail_url,
        category=course.category,
        difficulty=course.difficulty,
        learning_objectives=list(course.learning_objectives or []),
        prerequisites=list(course.prerequisites or []),
        tags=list(course.tags or []),
        estimated_hours=float(course.estimated_hours or 2.0),
        is_published=bool(course.is_published),
        created_at=_ensure_utc(course.created_at),
        updated_at=_ensure_utc(course.updated_at),
        **stats,
    )


def _build_course_detail(
    course: Course,
    db: Session,
    *,
    student_id: Optional[int] = None,
    for_student: bool = False,
) -> CourseDetailOut:
    bank_ids = _collect_bank_ids_from_course(course)
    bank_map: Dict[int, QuestionBankItem] = {}
    if bank_ids:
        for bitem in db.query(QuestionBankItem).filter(QuestionBankItem.id.in_(bank_ids)).all():
            bank_map[bitem.id] = bitem

    quiz_ids = _collect_quiz_ids_from_course(course)
    quiz_map: Dict[int, Quiz] = {}
    assignment_by_quiz: Dict[int, QuizAssignment] = {}
    if quiz_ids:
        for qz in (
            db.query(Quiz)
            .options(selectinload(Quiz.questions))
            .filter(Quiz.id.in_(quiz_ids))
            .all()
        ):
            quiz_map[qz.id] = qz
        if student_id is not None:
            for assg in (
                db.query(QuizAssignment)
                .options(selectinload(QuizAssignment.attempts))
                .filter(
                    QuizAssignment.student_id == student_id,
                    QuizAssignment.quiz_id.in_(quiz_ids),
                )
                .all()
            ):
                assignment_by_quiz[assg.quiz_id] = assg

    unit_progress_map: Dict[Tuple[str, int], CourseUnitProgress] = {}
    course_completion: Optional[CourseCompletion] = None
    if student_id is not None:
        for row in (
            db.query(CourseUnitProgress)
            .filter(CourseUnitProgress.student_id == student_id, CourseUnitProgress.course_id == course.id)
            .all()
        ):
            unit_progress_map[(row.unit_type, row.unit_id)] = row
        course_completion = (
            db.query(CourseCompletion)
            .filter(CourseCompletion.student_id == student_id, CourseCompletion.course_id == course.id)
            .first()
        )

    topics_out: List[CourseTopicOut] = []
    for t in sorted(course.topics or [], key=lambda x: (x.order_index, x.id)):
        if for_student and not t.is_published:
            continue
        t_prog = unit_progress_map.get(("topic", t.id))
        subs_out: List[CourseSubtopicOut] = []
        for s in sorted(t.subtopics or [], key=lambda x: (x.order_index, x.id)):
            s_prog = unit_progress_map.get(("subtopic", s.id))
            s_quiz_id = getattr(s, "quiz_id", None)
            s_quiz = quiz_map.get(s_quiz_id) if s_quiz_id else None
            subs_out.append(
                CourseSubtopicOut(
                    id=s.id,
                    topic_id=s.topic_id,
                    title=s.title,
                    description=s.description,
                    order_index=s.order_index,
                    content_blocks=list(s.content_blocks or []),
                    attached_questions=_hydrate_attached_questions(
                        s.attached_questions or [], bank_map, for_student=for_student
                    ),
                    quiz_id=s_quiz.id if s_quiz else None,
                    course_quiz=_serialize_unit_quiz(
                        s_quiz, assignment_by_quiz.get(s_quiz.id) if s_quiz else None
                    ),
                    is_completed=bool(s_prog and s_prog.is_completed),
                    completed_at=_ensure_utc(s_prog.completed_at) if (s_prog and s_prog.is_completed) else None,
                )
            )
        t_quiz_id = getattr(t, "quiz_id", None)
        t_quiz = quiz_map.get(t_quiz_id) if t_quiz_id else None
        topics_out.append(
            CourseTopicOut(
                id=t.id,
                course_id=t.course_id,
                title=t.title,
                description=t.description,
                order_index=t.order_index,
                is_published=bool(t.is_published),
                content_blocks=list(t.content_blocks or []),
                attached_questions=_hydrate_attached_questions(
                    t.attached_questions or [], bank_map, for_student=for_student
                ),
                quiz_id=t_quiz.id if t_quiz else None,
                course_quiz=_serialize_unit_quiz(
                    t_quiz, assignment_by_quiz.get(t_quiz.id) if t_quiz else None
                ),
                subtopics=subs_out,
                is_completed=bool(t_prog and t_prog.is_completed),
                completed_at=_ensure_utc(t_prog.completed_at) if (t_prog and t_prog.is_completed) else None,
            )
        )

    summary = _build_course_summary(
        course,
        unit_progress_map,
        course_completion,
        only_published_topics=for_student,
    )
    return CourseDetailOut(**summary.model_dump(), topics=topics_out)


# ==============================================================================
# ADMIN COURSE MANAGEMENT ROUTES
# ==============================================================================


@router.get("/admin/courses", response_model=List[CourseSummaryOut])
def list_admin_courses(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    courses = (
        db.query(Course)
        .options(
            selectinload(Course.topics).selectinload(CourseTopic.quiz).selectinload(Quiz.questions),
            selectinload(Course.topics)
            .selectinload(CourseTopic.subtopics)
            .selectinload(CourseSubtopic.quiz)
            .selectinload(Quiz.questions),
        )
        .order_by(Course.updated_at.desc(), Course.id.desc())
        .all()
    )
    return [_build_course_summary(c) for c in courses]


@router.post("/admin/courses", response_model=CourseDetailOut, status_code=status.HTTP_201_CREATED)
def create_course(
    payload: CourseCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = Course(
        title=payload.title.strip(),
        subtitle=payload.subtitle.strip() if payload.subtitle else None,
        description=payload.description.strip() if payload.description else None,
        thumbnail_url=payload.thumbnail_url.strip() if payload.thumbnail_url else None,
        category=payload.category.strip() or "General",
        difficulty=payload.difficulty,
        learning_objectives=_clean_str_list(payload.learning_objectives),
        prerequisites=_clean_str_list(payload.prerequisites),
        tags=_clean_str_list(payload.tags),
        estimated_hours=float(payload.estimated_hours),
        is_published=payload.is_published,
        created_by_id=admin.id,
    )
    db.add(course)
    db.commit()
    db.refresh(course)
    return _build_course_detail(course, db)


@router.get("/admin/courses/templates/content-blocks.docx")
def download_course_blocks_template_docx(
    _admin: User = Depends(require_admin),
):
    content = build_course_blocks_sample_docx_bytes()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": 'attachment; filename="quizportal_content_blocks_template.docx"'
        },
    )


@router.post("/admin/courses/parse-blocks-doc", response_model=ParsedBlocksDocOut)
async def parse_course_blocks_doc(
    file: UploadFile = File(...),
    _admin: User = Depends(require_admin),
):
    filename = file.filename or "lesson_blocks.docx"
    content = await file.read()
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(content) > 15 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file exceeds 15 MB size limit.",
        )

    try:
        blocks, warnings = parse_content_blocks_document(content, filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not blocks:
        reason = warnings[0] if warnings else "No valid content blocks were found in the document."
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)

    return ParsedBlocksDocOut(blocks=blocks, imported_count=len(blocks), warnings=warnings)


@router.get("/admin/courses/{course_id}", response_model=CourseDetailOut)
def get_admin_course(
    course_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id)
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")
    return _build_course_detail(course, db)


@router.patch("/admin/courses/{course_id}", response_model=CourseDetailOut)
def update_course(
    course_id: int,
    payload: CourseUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id)
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    if payload.title is not None:
        course.title = payload.title.strip()
    if payload.subtitle is not None:
        course.subtitle = payload.subtitle.strip() or None
    if payload.description is not None:
        course.description = payload.description.strip() or None
    if payload.thumbnail_url is not None:
        course.thumbnail_url = payload.thumbnail_url.strip() or None
    if payload.category is not None:
        course.category = payload.category.strip() or "General"
    if payload.difficulty is not None:
        course.difficulty = payload.difficulty
    if payload.learning_objectives is not None:
        course.learning_objectives = _clean_str_list(payload.learning_objectives)
    if payload.prerequisites is not None:
        course.prerequisites = _clean_str_list(payload.prerequisites)
    if payload.tags is not None:
        course.tags = _clean_str_list(payload.tags)
    if payload.estimated_hours is not None:
        course.estimated_hours = float(payload.estimated_hours)
    if payload.is_published is not None:
        course.is_published = payload.is_published

    db.commit()
    db.refresh(course)
    return _build_course_detail(course, db)


@router.put("/admin/courses/{course_id}/reorder", response_model=CourseDetailOut)
def reorder_course_hierarchy(
    course_id: int,
    payload: CourseReorderRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id)
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    topic_map = {t.id: t for t in course.topics}
    for idx, tid in enumerate(payload.topic_ids):
        if tid in topic_map:
            topic_map[tid].order_index = idx

    for topic_id, sub_ids in (payload.subtopic_orders or {}).items():
        top = topic_map.get(int(topic_id))
        if not top:
            continue
        sub_map = {s.id: s for s in top.subtopics}
        for s_idx, sid in enumerate(sub_ids):
            if sid in sub_map:
                sub_map[sid].order_index = s_idx

    db.commit()
    db.refresh(course)
    return _build_course_detail(course, db)


@router.delete("/admin/courses/{course_id}", status_code=status.HTTP_200_OK)
def delete_course(
    course_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")
    db.query(CourseUnitProgress).filter(CourseUnitProgress.course_id == course_id).delete()
    db.query(CourseCompletion).filter(CourseCompletion.course_id == course_id).delete()
    db.delete(course)
    db.commit()
    return {"deleted": True, "course_id": course_id}


@router.post("/admin/courses/{course_id}/topics", response_model=CourseTopicOut, status_code=status.HTTP_201_CREATED)
def create_course_topic(
    course_id: int,
    payload: TopicCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    course = db.query(Course).options(selectinload(Course.topics).selectinload(CourseTopic.subtopics)).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    clean_title = payload.title.strip()
    existing_same = next(
        (t for t in course.topics if (t.title or "").strip().lower() == clean_title.lower()),
        None,
    )
    if existing_same:
        created_at = _ensure_utc(existing_same.created_at)
        if created_at and (datetime.now(timezone.utc) - created_at).total_seconds() <= 5.0:
            return CourseTopicOut(
                id=existing_same.id,
                course_id=existing_same.course_id,
                title=existing_same.title,
                description=existing_same.description,
                order_index=existing_same.order_index,
                is_published=bool(existing_same.is_published),
                content_blocks=list(existing_same.content_blocks or []),
                attached_questions=list(existing_same.attached_questions or []),
                subtopics=[],
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'A topic named "{clean_title}" already exists in this course.',
        )

    next_idx = (
        payload.order_index
        if payload.order_index is not None
        else max([t.order_index for t in course.topics] + [-1]) + 1
    )
    if payload.quiz_id is not None:
        quiz_exists = db.query(Quiz.id).filter(Quiz.id == payload.quiz_id).first()
        if not quiz_exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Linked quiz not found.")

    topic = CourseTopic(
        course_id=course_id,
        title=clean_title,
        description=payload.description.strip() if payload.description else None,
        order_index=next_idx,
        is_published=payload.is_published,
        content_blocks=[b.model_dump() for b in payload.content_blocks],
        attached_questions=[q.model_dump() for q in payload.attached_questions],
        quiz_id=payload.quiz_id,
    )
    db.add(topic)
    db.commit()
    db.refresh(topic)
    linked_quiz = (
        db.query(Quiz).options(selectinload(Quiz.questions)).filter(Quiz.id == topic.quiz_id).first()
        if topic.quiz_id
        else None
    )
    return CourseTopicOut(
        id=topic.id,
        course_id=topic.course_id,
        title=topic.title,
        description=topic.description,
        order_index=topic.order_index,
        is_published=bool(topic.is_published),
        content_blocks=list(topic.content_blocks or []),
        attached_questions=list(topic.attached_questions or []),
        quiz_id=topic.quiz_id,
        course_quiz=_serialize_unit_quiz(linked_quiz),
        subtopics=[],
    )


@router.patch("/admin/courses/topics/{topic_id}", response_model=CourseTopicOut)
def update_course_topic(
    topic_id: int,
    payload: TopicUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    topic = (
        db.query(CourseTopic)
        .options(selectinload(CourseTopic.subtopics))
        .filter(CourseTopic.id == topic_id)
        .first()
    )
    if not topic:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found.")

    if payload.title is not None:
        topic.title = payload.title.strip()
    if payload.description is not None:
        topic.description = payload.description.strip() or None
    if payload.order_index is not None:
        topic.order_index = payload.order_index
    if payload.is_published is not None:
        topic.is_published = payload.is_published
    if payload.content_blocks is not None:
        topic.content_blocks = [b.model_dump() for b in payload.content_blocks]
    if payload.attached_questions is not None:
        topic.attached_questions = [q.model_dump() for q in payload.attached_questions]
    if "quiz_id" in payload.model_fields_set:
        if payload.quiz_id is not None:
            quiz_exists = db.query(Quiz.id).filter(Quiz.id == payload.quiz_id).first()
            if not quiz_exists:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Linked quiz not found.")
        topic.quiz_id = payload.quiz_id

    db.commit()
    db.refresh(topic)
    bank_ids = [
        int(q["bank_item_id"])
        for q in (topic.attached_questions or [])
        if isinstance(q, dict) and q.get("bank_item_id") is not None
    ]
    for sub in topic.subtopics or []:
        for q in sub.attached_questions or []:
            if isinstance(q, dict) and q.get("bank_item_id") is not None:
                bank_ids.append(int(q["bank_item_id"]))
    bank_map = (
        {b.id: b for b in db.query(QuestionBankItem).filter(QuestionBankItem.id.in_(list(set(bank_ids)))).all()}
        if bank_ids
        else {}
    )
    all_qids = [qid for qid in ([topic.quiz_id] + [s.quiz_id for s in (topic.subtopics or [])]) if qid is not None]
    quiz_map = (
        {
            qz.id: qz
            for qz in db.query(Quiz).options(selectinload(Quiz.questions)).filter(Quiz.id.in_(list(set(all_qids)))).all()
        }
        if all_qids
        else {}
    )
    return CourseTopicOut(
        id=topic.id,
        course_id=topic.course_id,
        title=topic.title,
        description=topic.description,
        order_index=topic.order_index,
        is_published=bool(topic.is_published),
        content_blocks=list(topic.content_blocks or []),
        attached_questions=_hydrate_attached_questions(topic.attached_questions or [], bank_map),
        quiz_id=topic.quiz_id,
        course_quiz=_serialize_unit_quiz(quiz_map.get(topic.quiz_id)) if topic.quiz_id else None,
        subtopics=[
            CourseSubtopicOut(
                id=s.id,
                topic_id=s.topic_id,
                title=s.title,
                description=s.description,
                order_index=s.order_index,
                content_blocks=list(s.content_blocks or []),
                attached_questions=_hydrate_attached_questions(s.attached_questions or [], bank_map),
                quiz_id=s.quiz_id,
                course_quiz=_serialize_unit_quiz(quiz_map.get(s.quiz_id)) if s.quiz_id else None,
            )
            for s in sorted(topic.subtopics or [], key=lambda x: (x.order_index, x.id))
        ],
    )


@router.delete("/admin/courses/topics/{topic_id}", status_code=status.HTTP_200_OK)
def delete_course_topic(
    topic_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    topic = db.query(CourseTopic).options(selectinload(CourseTopic.subtopics)).filter(CourseTopic.id == topic_id).first()
    if not topic:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found.")
    sub_ids = [s.id for s in topic.subtopics]
    if sub_ids:
        db.query(CourseUnitProgress).filter(
            CourseUnitProgress.unit_type == "subtopic",
            CourseUnitProgress.unit_id.in_(sub_ids),
        ).delete(synchronize_session=False)
    db.query(CourseUnitProgress).filter(
        CourseUnitProgress.unit_type == "topic",
        CourseUnitProgress.unit_id == topic_id,
    ).delete(synchronize_session=False)
    db.delete(topic)
    db.commit()
    return {"deleted": True, "topic_id": topic_id}


@router.post("/admin/courses/topics/{topic_id}/subtopics", response_model=CourseSubtopicOut, status_code=status.HTTP_201_CREATED)
def create_course_subtopic(
    topic_id: int,
    payload: SubtopicCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    topic = (
        db.query(CourseTopic)
        .options(selectinload(CourseTopic.subtopics))
        .filter(CourseTopic.id == topic_id)
        .first()
    )
    if not topic:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found.")

    clean_title = payload.title.strip()
    existing_same = next(
        (s for s in topic.subtopics if (s.title or "").strip().lower() == clean_title.lower()),
        None,
    )
    if existing_same:
        created_at = _ensure_utc(existing_same.created_at)
        if created_at and (datetime.now(timezone.utc) - created_at).total_seconds() <= 5.0:
            return CourseSubtopicOut(
                id=existing_same.id,
                topic_id=existing_same.topic_id,
                title=existing_same.title,
                description=existing_same.description,
                order_index=existing_same.order_index,
                content_blocks=list(existing_same.content_blocks or []),
                attached_questions=list(existing_same.attached_questions or []),
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'A subtopic named "{clean_title}" already exists under this topic.',
        )

    next_idx = (
        payload.order_index
        if payload.order_index is not None
        else max([s.order_index for s in topic.subtopics] + [-1]) + 1
    )
    if payload.quiz_id is not None:
        quiz_exists = db.query(Quiz.id).filter(Quiz.id == payload.quiz_id).first()
        if not quiz_exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Linked quiz not found.")

    sub = CourseSubtopic(
        topic_id=topic_id,
        title=clean_title,
        description=payload.description.strip() if payload.description else None,
        order_index=next_idx,
        content_blocks=[b.model_dump() for b in payload.content_blocks],
        attached_questions=[q.model_dump() for q in payload.attached_questions],
        quiz_id=payload.quiz_id,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    linked_quiz = (
        db.query(Quiz).options(selectinload(Quiz.questions)).filter(Quiz.id == sub.quiz_id).first()
        if sub.quiz_id
        else None
    )
    return CourseSubtopicOut(
        id=sub.id,
        topic_id=sub.topic_id,
        title=sub.title,
        description=sub.description,
        order_index=sub.order_index,
        content_blocks=list(sub.content_blocks or []),
        attached_questions=list(sub.attached_questions or []),
        quiz_id=sub.quiz_id,
        course_quiz=_serialize_unit_quiz(linked_quiz),
    )


@router.patch("/admin/courses/subtopics/{subtopic_id}", response_model=CourseSubtopicOut)
def update_course_subtopic(
    subtopic_id: int,
    payload: SubtopicUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sub = db.query(CourseSubtopic).filter(CourseSubtopic.id == subtopic_id).first()
    if not sub:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subtopic not found.")

    if payload.title is not None:
        sub.title = payload.title.strip()
    if payload.description is not None:
        sub.description = payload.description.strip() or None
    if payload.order_index is not None:
        sub.order_index = payload.order_index
    if payload.content_blocks is not None:
        sub.content_blocks = [b.model_dump() for b in payload.content_blocks]
    if payload.attached_questions is not None:
        sub.attached_questions = [q.model_dump() for q in payload.attached_questions]
    if "quiz_id" in payload.model_fields_set:
        if payload.quiz_id is not None:
            quiz_exists = db.query(Quiz.id).filter(Quiz.id == payload.quiz_id).first()
            if not quiz_exists:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Linked quiz not found.")
        sub.quiz_id = payload.quiz_id

    db.commit()
    db.refresh(sub)
    bank_ids = [
        int(q["bank_item_id"])
        for q in (sub.attached_questions or [])
        if isinstance(q, dict) and q.get("bank_item_id") is not None
    ]
    bank_map = (
        {b.id: b for b in db.query(QuestionBankItem).filter(QuestionBankItem.id.in_(list(set(bank_ids)))).all()}
        if bank_ids
        else {}
    )
    linked_quiz = (
        db.query(Quiz).options(selectinload(Quiz.questions)).filter(Quiz.id == sub.quiz_id).first()
        if sub.quiz_id
        else None
    )
    return CourseSubtopicOut(
        id=sub.id,
        topic_id=sub.topic_id,
        title=sub.title,
        description=sub.description,
        order_index=sub.order_index,
        content_blocks=list(sub.content_blocks or []),
        attached_questions=_hydrate_attached_questions(sub.attached_questions or [], bank_map),
        quiz_id=sub.quiz_id,
        course_quiz=_serialize_unit_quiz(linked_quiz),
    )


@router.delete("/admin/courses/subtopics/{subtopic_id}", status_code=status.HTTP_200_OK)
def delete_course_subtopic(
    subtopic_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sub = db.query(CourseSubtopic).filter(CourseSubtopic.id == subtopic_id).first()
    if not sub:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subtopic not found.")
    db.query(CourseUnitProgress).filter(
        CourseUnitProgress.unit_type == "subtopic",
        CourseUnitProgress.unit_id == subtopic_id,
    ).delete(synchronize_session=False)
    db.delete(sub)
    db.commit()
    return {"deleted": True, "subtopic_id": subtopic_id}


# ==============================================================================
# STUDENT LEARNING & COURSE COMPLETION ROUTES
# ==============================================================================


@router.get("/student/courses", response_model=List[CourseSummaryOut])
def list_student_courses(
    category: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    query = (
        db.query(Course)
        .options(
            selectinload(Course.topics).selectinload(CourseTopic.quiz).selectinload(Quiz.questions),
            selectinload(Course.topics)
            .selectinload(CourseTopic.subtopics)
            .selectinload(CourseSubtopic.quiz)
            .selectinload(Quiz.questions),
        )
        .filter(Course.is_published == True)  # noqa: E712
        .order_by(Course.updated_at.desc(), Course.id.desc())
    )
    courses = query.all()

    if category and category != "All":
        cat_l = category.strip().lower()
        courses = [c for c in courses if (c.category or "").lower() == cat_l]
    if search and search.strip():
        q = search.strip().lower()
        courses = [
            c
            for c in courses
            if q in (c.title or "").lower()
            or q in (c.subtitle or "").lower()
            or q in (c.category or "").lower()
            or any(q in str(tag).lower() for tag in (c.tags or []))
        ]

    course_ids = [c.id for c in courses]
    progress_by_course: Dict[int, Dict[Tuple[str, int], CourseUnitProgress]] = {}
    completion_by_course: Dict[int, CourseCompletion] = {}

    if course_ids:
        for row in (
            db.query(CourseUnitProgress)
            .filter(CourseUnitProgress.student_id == student.id, CourseUnitProgress.course_id.in_(course_ids))
            .all()
        ):
            progress_by_course.setdefault(row.course_id, {})[(row.unit_type, row.unit_id)] = row

        for comp in (
            db.query(CourseCompletion)
            .filter(CourseCompletion.student_id == student.id, CourseCompletion.course_id.in_(course_ids))
            .all()
        ):
            completion_by_course[comp.course_id] = comp

    return [
        _build_course_summary(
            c,
            unit_progress_map=progress_by_course.get(c.id),
            course_completion=completion_by_course.get(c.id),
            only_published_topics=True,
        )
        for c in courses
    ]


@router.get("/student/courses/{course_id}", response_model=CourseDetailOut)
def get_student_course_detail(
    course_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id, Course.is_published == True)  # noqa: E712
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")
    return _build_course_detail(course, db, student_id=student.id, for_student=True)


def _serialize_course_progress(course: Course, student_id: int, db: Session) -> CourseProgressResponse:
    unit_rows = (
        db.query(CourseUnitProgress)
        .filter(CourseUnitProgress.student_id == student_id, CourseUnitProgress.course_id == course.id)
        .all()
    )
    unit_map = {(r.unit_type, r.unit_id): r for r in unit_rows}
    comp = (
        db.query(CourseCompletion)
        .filter(CourseCompletion.student_id == student_id, CourseCompletion.course_id == course.id)
        .first()
    )
    stats = _compute_course_stats(course, unit_map, comp, only_published_topics=True)
    return CourseProgressResponse(
        course_id=course.id,
        completed_units=stats["completed_units"],
        total_units=stats["total_units"],
        progress_percentage=stats["progress_percentage"],
        is_completed=stats["is_completed"],
        completed_at=stats["completed_at"],
        completed_topic_ids=[
            uid for (utype, uid), r in unit_map.items() if utype == "topic" and r.is_completed
        ],
        completed_subtopic_ids=[
            uid for (utype, uid), r in unit_map.items() if utype == "subtopic" and r.is_completed
        ],
    )


@router.post("/student/courses/{course_id}/progress", response_model=CourseProgressResponse)
def toggle_course_unit_progress(
    course_id: int,
    payload: UnitCompletionToggleRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id, Course.is_published == True)  # noqa: E712
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    published_topics = [t for t in course.topics if t.is_published]
    valid_topic_ids = {t.id for t in published_topics}
    valid_subtopic_ids = {s.id for t in published_topics for s in t.subtopics}
    if payload.unit_type == "topic" and payload.unit_id not in valid_topic_ids:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic does not belong to this course.")
    if payload.unit_type == "subtopic" and payload.unit_id not in valid_subtopic_ids:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subtopic does not belong to this course.")

    now = datetime.now(timezone.utc)
    existing = (
        db.query(CourseUnitProgress)
        .filter(
            CourseUnitProgress.student_id == student.id,
            CourseUnitProgress.unit_type == payload.unit_type,
            CourseUnitProgress.unit_id == payload.unit_id,
        )
        .first()
    )
    if existing:
        existing.is_completed = payload.is_completed
        existing.completed_at = now if payload.is_completed else None
    else:
        db.add(
            CourseUnitProgress(
                student_id=student.id,
                course_id=course_id,
                unit_type=payload.unit_type,
                unit_id=payload.unit_id,
                is_completed=payload.is_completed,
                completed_at=now if payload.is_completed else None,
            )
        )
    db.commit()
    return _serialize_course_progress(course, student.id, db)


@router.post("/student/courses/{course_id}/units/{unit_type}/{unit_id}/quiz/open", response_model=StudentAssignmentOut)
def open_course_unit_quiz(
    course_id: int,
    unit_type: str,
    unit_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    if unit_type not in {"topic", "subtopic"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid unit_type.")

    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id, Course.is_published == True)  # noqa: E712
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    published_topics = [t for t in course.topics if t.is_published]
    target_quiz_id: Optional[int] = None
    if unit_type == "topic":
        topic = next((t for t in published_topics if t.id == unit_id), None)
        if not topic:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found in this course.")
        target_quiz_id = topic.quiz_id
    else:
        sub = next(
            (s for t in published_topics for s in (t.subtopics or []) if s.id == unit_id),
            None,
        )
        if not sub:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subtopic not found in this course.")
        target_quiz_id = sub.quiz_id

    if not target_quiz_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No course quiz attached to this lesson.")

    quiz = (
        db.query(Quiz)
        .options(selectinload(Quiz.questions))
        .filter(Quiz.id == target_quiz_id)
        .first()
    )
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course quiz not found.")
    if not quiz.questions:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This course quiz has no questions yet.")

    assignment = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
        )
        .filter(QuizAssignment.quiz_id == quiz.id, QuizAssignment.student_id == student.id)
        .first()
    )
    if not assignment:
        assignment = QuizAssignment(
            quiz_id=quiz.id,
            student_id=student.id,
            assigned_by_id=quiz.created_by_id or student.id,
            status="pending",
        )
        db.add(assignment)
        db.commit()
        assignment = (
            db.query(QuizAssignment)
            .options(
                selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
                selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
            )
            .filter(QuizAssignment.id == assignment.id)
            .first()
        )
    return _serialize_assignment_out(assignment, db)


@router.post("/student/courses/{course_id}/complete", response_model=CourseProgressResponse)
def toggle_course_completion(
    course_id: int,
    payload: CourseCompletionToggleRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id, Course.is_published == True)  # noqa: E712
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    now = datetime.now(timezone.utc)
    comp = (
        db.query(CourseCompletion)
        .filter(CourseCompletion.student_id == student.id, CourseCompletion.course_id == course_id)
        .first()
    )
    if comp:
        comp.is_completed = payload.is_completed
        comp.completed_at = now if payload.is_completed else None
    else:
        db.add(
            CourseCompletion(
                student_id=student.id,
                course_id=course_id,
                is_completed=payload.is_completed,
                completed_at=now if payload.is_completed else None,
            )
        )
    db.commit()
    return _serialize_course_progress(course, student.id, db)


@router.post("/student/courses/{course_id}/units/{unit_type}/{unit_id}/quiz/open", response_model=StudentAssignmentOut)
def open_course_unit_quiz(
    course_id: int,
    unit_type: str,
    unit_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    if unit_type not in {"topic", "subtopic"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid unit_type.")

    course = (
        db.query(Course)
        .options(selectinload(Course.topics).selectinload(CourseTopic.subtopics))
        .filter(Course.id == course_id, Course.is_published == True)  # noqa: E712
        .first()
    )
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    published_topics = [t for t in course.topics if t.is_published]
    target_quiz_id: Optional[int] = None
    if unit_type == "topic":
        topic = next((t for t in published_topics if t.id == unit_id), None)
        if not topic:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found in this course.")
        target_quiz_id = topic.quiz_id
    else:
        sub = next(
            (s for t in published_topics for s in (t.subtopics or []) if s.id == unit_id),
            None,
        )
        if not sub:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subtopic not found in this course.")
        target_quiz_id = sub.quiz_id

    if not target_quiz_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No course quiz attached to this lesson.")

    quiz = (
        db.query(Quiz)
        .options(selectinload(Quiz.questions))
        .filter(Quiz.id == target_quiz_id)
        .first()
    )
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course quiz not found.")
    if not quiz.questions:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This course quiz has no questions yet.")

    assignment = (
        db.query(QuizAssignment)
        .options(
            selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
            selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
        )
        .filter(QuizAssignment.quiz_id == quiz.id, QuizAssignment.student_id == student.id)
        .first()
    )
    if not assignment:
        assignment = QuizAssignment(
            quiz_id=quiz.id,
            student_id=student.id,
            assigned_by_id=quiz.created_by_id or student.id,
            status="pending",
        )
        db.add(assignment)
        db.commit()
        assignment = (
            db.query(QuizAssignment)
            .options(
                selectinload(QuizAssignment.quiz).selectinload(Quiz.questions),
                selectinload(QuizAssignment.attempts).selectinload(QuizAttempt.quiz).selectinload(Quiz.questions),
            )
            .filter(QuizAssignment.id == assignment.id)
            .first()
        )
    return _serialize_assignment_out(assignment, db)
