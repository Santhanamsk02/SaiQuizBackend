from datetime import datetime
from typing import Any, Dict, List, Optional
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
