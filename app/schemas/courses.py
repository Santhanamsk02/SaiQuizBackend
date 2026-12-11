from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


CourseDifficulty = Literal["Beginner", "Intermediate", "Advanced"]


class ContentBlockSchema(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    type: Literal[
        "heading",
        "paragraph",
        "definition",
        "image",
        "code",
        "table",
        "accordion",
        "example",
        "interview_qa",
        "quiz",
        "diagram",
        "callout",
        "video",
        "formula",
        "practice_task",
        "references",
    ]
    data: Dict[str, Any] = Field(default_factory=dict)


class AttachedCourseQuestionSchema(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    source: Literal["manual", "question_bank"] = "manual"
    bank_item_id: Optional[int] = None
    question_type: Literal["mcq", "multiple_select", "true_false", "fillup", "match", "coding", "sql"]
    prompt: str = ""
    marks: float = Field(default=1.0, ge=0.5, le=100.0)
    subject: Optional[str] = None
    topic: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)


class CourseCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    subtitle: Optional[str] = Field(default=None, max_length=300)
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None
    category: str = Field(default="General", min_length=1, max_length=120)
    difficulty: CourseDifficulty = "Beginner"
    learning_objectives: List[str] = Field(default_factory=list)
    prerequisites: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    estimated_hours: float = Field(default=2.0, ge=0.25, le=500.0)
    is_published: bool = True


class CourseUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    subtitle: Optional[str] = Field(default=None, max_length=300)
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None
    category: Optional[str] = Field(default=None, min_length=1, max_length=120)
    difficulty: Optional[CourseDifficulty] = None
    learning_objectives: Optional[List[str]] = None
    prerequisites: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    estimated_hours: Optional[float] = Field(default=None, ge=0.25, le=500.0)
    is_published: Optional[bool] = None


class TopicCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: Optional[str] = None
    order_index: Optional[int] = None
    is_published: bool = True
    content_blocks: List[ContentBlockSchema] = Field(default_factory=list)
    attached_questions: List[AttachedCourseQuestionSchema] = Field(default_factory=list)
    quiz_id: Optional[int] = None


class TopicUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    description: Optional[str] = None
    order_index: Optional[int] = None
    is_published: Optional[bool] = None
    content_blocks: Optional[List[ContentBlockSchema]] = None
    attached_questions: Optional[List[AttachedCourseQuestionSchema]] = None
    quiz_id: Optional[int] = None


class CourseReorderRequest(BaseModel):
    topic_ids: List[int] = Field(default_factory=list)
    subtopic_orders: Dict[int, List[int]] = Field(default_factory=dict)


class SubtopicCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: Optional[str] = None
    order_index: Optional[int] = None
    content_blocks: List[ContentBlockSchema] = Field(default_factory=list)
    attached_questions: List[AttachedCourseQuestionSchema] = Field(default_factory=list)
    quiz_id: Optional[int] = None


class SubtopicUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    description: Optional[str] = None
    order_index: Optional[int] = None
    content_blocks: Optional[List[ContentBlockSchema]] = None
    attached_questions: Optional[List[AttachedCourseQuestionSchema]] = None
    quiz_id: Optional[int] = None


class CourseUnitQuizSummaryOut(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    duration_minutes: int
    passing_percentage: float
    max_violations: int
    show_answer: bool = True
    questions_to_ask: Optional[int] = None
    effective_question_count: int = 0
    question_count: int = 0
    max_attempts: int = 1
    total_marks: float = 0.0
    student_assignment_id: Optional[int] = None
    attempts_used: int = 0
    has_in_progress_attempt: bool = False
    can_start_new_attempt: bool = True
    latest_attempt_id: Optional[int] = None
    latest_percentage: Optional[float] = None
    latest_passed: Optional[bool] = None


class CourseSubtopicOut(BaseModel):
    id: int
    topic_id: int
    title: str
    description: Optional[str] = None
    order_index: int
    content_blocks: List[Dict[str, Any]] = Field(default_factory=list)
    attached_questions: List[Dict[str, Any]] = Field(default_factory=list)
    quiz_id: Optional[int] = None
    course_quiz: Optional[CourseUnitQuizSummaryOut] = None
    is_completed: bool = False
    completed_at: Optional[datetime] = None


class CourseTopicOut(BaseModel):
    id: int
    course_id: int
    title: str
    description: Optional[str] = None
    order_index: int
    is_published: bool = True
    content_blocks: List[Dict[str, Any]] = Field(default_factory=list)
    attached_questions: List[Dict[str, Any]] = Field(default_factory=list)
    quiz_id: Optional[int] = None
    course_quiz: Optional[CourseUnitQuizSummaryOut] = None
    subtopics: List[CourseSubtopicOut] = Field(default_factory=list)
    is_completed: bool = False
    completed_at: Optional[datetime] = None


class CourseSummaryOut(BaseModel):
    id: int
    title: str
    subtitle: Optional[str] = None
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None
    category: str
    difficulty: str
    learning_objectives: List[str] = Field(default_factory=list)
    prerequisites: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    estimated_hours: float
    is_published: bool
    topics_count: int = 0
    subtopics_count: int = 0
    blocks_count: int = 0
    questions_count: int = 0
    completed_units: int = 0
    total_units: int = 0
    progress_percentage: float = 0.0
    is_completed: bool = False
    completed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CourseDetailOut(CourseSummaryOut):
    topics: List[CourseTopicOut] = Field(default_factory=list)


class UnitCompletionToggleRequest(BaseModel):
    unit_type: Literal["topic", "subtopic"]
    unit_id: int
    is_completed: bool = True


class CourseCompletionToggleRequest(BaseModel):
    is_completed: bool = True


class CourseProgressResponse(BaseModel):
    course_id: int
    completed_units: int
    total_units: int
    progress_percentage: float
    is_completed: bool
    completed_at: Optional[datetime] = None
    completed_topic_ids: List[int] = Field(default_factory=list)
    completed_subtopic_ids: List[int] = Field(default_factory=list)


class ParsedBlocksDocOut(BaseModel):
    blocks: List[ContentBlockSchema] = Field(default_factory=list)
    imported_count: int = 0
    warnings: List[str] = Field(default_factory=list)
