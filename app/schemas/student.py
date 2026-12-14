from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class StudentAttemptSummaryOut(BaseModel):
    attempt_id: int
    attempt_number: int
    status: str
    score: Optional[float] = None
    max_score: float
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int
    started_at: datetime
    submitted_at: Optional[datetime] = None


class StudentAssignmentOut(BaseModel):
    assignment_id: int
    quiz_id: int
    quiz_title: str
    quiz_description: Optional[str] = None
    duration_minutes: int
    passing_percentage: float
    max_violations: int
    show_answer: bool = False
    is_course_quiz: bool = False
    question_count: int
    questions_to_ask: Optional[int] = None
    effective_question_count: int
    max_attempts: int
    attempts_used: int
    can_start_new_attempt: bool
    has_in_progress_attempt: bool
    total_marks: float
    status: str
    due_at: Optional[datetime] = None
    assigned_at: datetime
    attempt_id: Optional[int] = None
    attempt_number: Optional[int] = None
    attempt_status: Optional[str] = None
    score: Optional[float] = None
    max_score: Optional[float] = None
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int = 0
    submitted_at: Optional[datetime] = None
    attempt_history: List[StudentAttemptSummaryOut] = Field(default_factory=list)


class StartAttemptResponse(BaseModel):
    attempt_id: int
    attempt_number: int
    max_attempts: int
    assignment_id: int
    quiz_id: int
    quiz_title: str
    quiz_description: Optional[str] = None
    duration_minutes: int
    passing_percentage: float
    max_violations: int
    show_answer: bool = False
    is_course_quiz: bool = False
    violation_count: int
    status: str
    started_at: datetime
    expires_at: datetime
    remaining_seconds: int
    sections: List[Dict[str, Any]] = Field(default_factory=list)
    questions: List[Dict[str, Any]]
    draft_answers: Dict[str, Any]
    revealed_answers: Dict[str, Any] = Field(default_factory=dict)


class SaveDraftAnswerRequest(BaseModel):
    answers: Dict[str, Any] = Field(default_factory=dict)


class CheckAnswerRequest(BaseModel):
    question_id: int
    answer: Any
    partial: bool = False


class CheckAnswerResponse(BaseModel):
    question_id: int
    is_correct: bool
    earned_marks: float
    max_marks: float
    student_answer: Any
    correct_answer: Any
    correct_option_index: Optional[int] = None
    explanation: Optional[str] = None
    locked: bool = True
    already_locked: bool = False
    partial: bool = False


class TimerPauseRequest(BaseModel):
    paused: bool


class TimerPauseResponse(BaseModel):
    paused: bool
    paused_seconds: int
    expires_at: datetime
    remaining_seconds: int


class RecordViolationRequest(BaseModel):
    violation_type: str = Field(min_length=2, max_length=50)
    details: Optional[str] = Field(default=None, max_length=255)


class RecordViolationResponse(BaseModel):
    attempt_id: int
    violation_count: int
    max_violations: int
    auto_submitted: bool
    status: str
    message: str


class SubmitAttemptRequest(BaseModel):
    answers: Dict[str, Any] = Field(default_factory=dict)


class StudentAttemptResultOut(BaseModel):
    attempt_id: int
    attempt_number: int
    max_attempts: int
    quiz_id: int
    quiz_title: str
    status: str
    score: float
    max_score: float
    percentage: float
    passed: bool
    violation_count: int
    max_violations: int
    started_at: datetime
    submitted_at: datetime
    graded_details: List[Dict[str, Any]]


class StudentAllResultsAttemptOut(BaseModel):
    attempt_id: int
    assignment_id: int
    quiz_id: int
    quiz_title: str
    attempt_number: int
    max_attempts: int
    status: str
    score: float
    max_score: float
    percentage: float
    passed: bool
    violation_count: int
    max_violations: int
    correct_count: int
    total_questions: int
    duration_seconds: int
    started_at: datetime
    submitted_at: datetime


class StudentQuestionTypeBreakdownOut(BaseModel):
    question_type: str
    total_questions: int
    correct_count: int
    earned_marks: float
    max_marks: float
    accuracy_percentage: float


class StudentAllResultsResponse(BaseModel):
    summary: Dict[str, Any]
    by_question_type: List[StudentQuestionTypeBreakdownOut]
    attempts: List[StudentAllResultsAttemptOut]


# --- Coding Practice Module ---
class CodingPracticeTopicStatsOut(BaseModel):
    topic: str
    total: int
    solved: int
    attempted: int
    revisit: int = 0
    unanswered: int
    easy_total: int
    easy_solved: int
    medium_total: int
    medium_solved: int
    hard_total: int
    hard_solved: int
    subtopics: List[str] = Field(default_factory=list)


class CodingPracticeQuestionSummaryOut(BaseModel):
    id: int
    question_type: str = "coding"
    title: str
    prompt: str
    subject: str
    topic: str
    subtopic: str
    difficulty: str
    marks: float
    recommended_minutes: int
    testcase_count: int
    sample_count: int
    database_key: str = ""
    database_name: str = ""
    practice_order: int = 0
    status: str  # "unanswered" | "attempted" | "solved"
    best_passed_count: int = 0
    total_count: int = 0
    attempts_count: int = 0
    best_elapsed_seconds: Optional[int] = None
    last_elapsed_seconds: int = 0
    solved_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CodingPracticeListResponse(BaseModel):
    summary: Dict[str, int]
    topics: List[CodingPracticeTopicStatsOut]
    available_filters: Dict[str, List[str]]
    questions: List[CodingPracticeQuestionSummaryOut]


class CodingPracticeProgressOut(BaseModel):
    bank_item_id: int
    status: str
    best_passed_count: int = 0
    total_count: int = 0
    last_code: Optional[str] = None
    attempts_count: int = 0
    last_elapsed_seconds: int = 0
    best_elapsed_seconds: Optional[int] = None
    solved_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CodingPracticeDetailOut(BaseModel):
    id: int
    subject: str
    topic: str
    subtopic: str
    difficulty: str
    recommended_minutes: int
    marks: float
    prompt: str
    question_type: str = "coding"
    payload: Dict[str, Any]
    progress: CodingPracticeProgressOut
    queue_ids: List[int] = Field(default_factory=list)


class CodingPracticeSaveRequest(BaseModel):
    code: str
    elapsed_seconds: int = Field(default=0, ge=0)


class CodingPracticeSubmitRequest(BaseModel):
    code: str
    passed_count: int = Field(default=0, ge=0)
    total_count: int = Field(default=0, ge=0)
    elapsed_seconds: int = Field(default=0, ge=0)


class CodingPracticeStatusRequest(BaseModel):
    status: Literal["unanswered", "attempted", "solved", "revisit"]


class StudentProfileHeatmapDayOut(BaseModel):
    date: str
    count: int


class StudentProfileUpdateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    phone: Optional[str] = Field(default=None, max_length=25)
    current_password: Optional[str] = Field(default=None, max_length=128)
    new_password: Optional[str] = Field(default=None, min_length=6, max_length=128)


class StudentProfileResponse(BaseModel):
    student: Dict[str, Any]
    rank: int
    total_students: int
    coding_summary: Dict[str, int]
    quiz_summary: Dict[str, Any]
    topic_breakdown: List[CodingPracticeTopicStatsOut]
    heatmap: List[StudentProfileHeatmapDayOut]
    heatmap_stats: Dict[str, int]
    recent_solved: List[CodingPracticeQuestionSummaryOut]
    recent_attempted: List[CodingPracticeQuestionSummaryOut]
    recent_quizzes: List[StudentAllResultsAttemptOut]
    friendly_match_stats: Dict[str, Any] = Field(default_factory=dict)


class StudentLeaderboardEntryOut(BaseModel):
    rank: int
    student_id: int
    name: str
    joined_at: Optional[datetime] = None
    total_solved: int = 0
    coding_solved: int = 0
    sql_solved: int = 0
    mcq_solved: int = 0
    total_problems: int = 0
    easy_solved: int = 0
    medium_solved: int = 0
    hard_solved: int = 0
    max_streak: int = 0
    current_streak: int = 0
    active_days: int = 0
    quiz_avg_percentage: float = 0.0
    quizzes_attended: int = 0
    is_current_user: bool = False


class StudentLeaderboardResponse(BaseModel):
    current_student_id: int
    my_rank: int
    total_students: int
    total_problems: int
    entries: List[StudentLeaderboardEntryOut]


class StudentPracticeSubmissionDetailOut(BaseModel):
    student_id: int
    student_name: str
    bank_item_id: int
    question_type: str = "coding"
    title: str
    prompt: str
    description: str = ""
    topic: str
    difficulty: str
    marks: float
    recommended_minutes: int
    database_key: str = ""
    database_name: str = ""
    constraints: List[str] = Field(default_factory=list)
    example_testcases: List[Dict[str, Any]] = Field(default_factory=list)
    language: str = "java"
    status: str
    code: Optional[str] = None
    best_passed_count: int = 0
    total_count: int = 0
    attempts_count: int = 0
    best_elapsed_seconds: Optional[int] = None
    last_elapsed_seconds: int = 0
    solved_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class McqPracticeCheckRequest(BaseModel):
    answer: Any = None


class McqPracticeCheckResponse(BaseModel):
    bank_item_id: int
    status: str
    is_correct: bool
    earned_marks: float
    max_marks: float
    student_answer: Any = None
    correct_answer: Any = None
    correct_option_index: Optional[int] = None
    explanation: Optional[str] = None
    last_answer: Any = None
    attempts_count: int = 0
    solved_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class McqPracticeStatusRequest(BaseModel):
    status: Literal["unanswered", "attempted", "solved", "revisit"]


class McqPracticeQuestionOut(BaseModel):
    id: int
    subject: str
    topic: str
    question_type: str
    prompt: str
    marks: float
    payload: Dict[str, Any]
    status: str = "unanswered"
    is_correct: bool = False
    earned_marks: float = 0.0
    attempts_count: int = 0
    last_answer: Any = None
    last_check: Optional[McqPracticeCheckResponse] = None
    solved_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class McqPracticeSubjectStatsOut(BaseModel):
    subject: str
    total: int
    solved: int
    revisit: int = 0
    attempted: int
    unanswered: int
    topics: List[str] = []


class McqPracticeListResponse(BaseModel):
    total_count: int = 0
    page: Optional[int] = None
    page_size: Optional[int] = None
    total_pages: Optional[int] = None
    summary: Dict[str, Any]
    subjects: List[McqPracticeSubjectStatsOut]
    available_filters: Dict[str, Any]
    questions: List[McqPracticeQuestionOut]
