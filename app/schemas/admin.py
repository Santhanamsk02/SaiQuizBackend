from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


# --- Student Management ---
class StudentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=25)
    password: Optional[str] = Field(default=None, min_length=6, max_length=128)

    @field_validator("name", "phone")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class StudentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, min_length=7, max_length=25)
    is_active: Optional[bool] = None


class StudentOut(BaseModel):
    id: int
    name: str
    email: EmailStr
    phone: Optional[str] = None
    role: str
    is_active: bool
    created_at: datetime
    assigned_count: int = 0
    completed_count: int = 0
    average_percentage: Optional[float] = None

    model_config = {"from_attributes": True}


class StudentCreatedResponse(BaseModel):
    student: StudentOut
    initial_password: str


class StudentPasswordResetResponse(BaseModel):
    student_id: int
    email: EmailStr
    new_password: str


# --- Quiz & Question Management ---
QuestionType = Literal["mcq", "fillup", "match", "true_false"]


def validate_and_normalize_question_payload(q_type: QuestionType, p: Dict[str, Any]) -> Dict[str, Any]:
    if q_type == "mcq":
        options = p.get("options")
        correct_idx = p.get("correct_option_index")
        if not isinstance(options, list) or not (2 <= len(options) <= 6):
            raise ValueError("MCQ requires 2 to 6 options")
        cleaned_options = [str(opt).strip() for opt in options]
        if any(not opt for opt in cleaned_options):
            raise ValueError("MCQ options cannot be empty")
        if not isinstance(correct_idx, int) or not (0 <= correct_idx < len(cleaned_options)):
            raise ValueError("MCQ correct_option_index is out of bounds")
        return {
            "options": cleaned_options,
            "correct_option_index": correct_idx,
        }

    if q_type == "fillup":
        accepted = p.get("accepted_answers")
        if not isinstance(accepted, list) or len(accepted) < 1:
            raise ValueError("Fillup requires at least one accepted answer")
        cleaned_accepted = [str(a).strip() for a in accepted if str(a).strip()]
        if not cleaned_accepted:
            raise ValueError("Accepted answers cannot be empty")
        return {
            "accepted_answers": cleaned_accepted,
            "case_sensitive": bool(p.get("case_sensitive", False)),
        }

    if q_type == "match":
        pairs = p.get("pairs")
        if not isinstance(pairs, list) or not (2 <= len(pairs) <= 8):
            raise ValueError("Match question requires 2 to 8 pairs")
        cleaned_pairs = []
        for pair in pairs:
            if not isinstance(pair, dict):
                raise ValueError("Each match pair must be an object with left and right")
            left = str(pair.get("left", "")).strip()
            right = str(pair.get("right", "")).strip()
            if not left or not right:
                raise ValueError("Match pair left and right values cannot be empty")
            cleaned_pairs.append({"left": left, "right": right})
        return {"pairs": cleaned_pairs}

    # true_false
    correct_answer = p.get("correct_answer")
    if not isinstance(correct_answer, bool):
        raise ValueError("True/False question requires a boolean correct_answer")
    return {"correct_answer": correct_answer}


class QuestionIn(BaseModel):
    question_type: QuestionType
    prompt: str = Field(min_length=1, max_length=4000)
    marks: float = Field(default=1.0, gt=0, le=100)
    payload: Dict[str, Any]
    bank_item_id: Optional[int] = None

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Question prompt cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_payload_by_type(self) -> "QuestionIn":
        self.payload = validate_and_normalize_question_payload(self.question_type, self.payload or {})
        return self


class QuestionOut(BaseModel):
    id: int
    order_index: int
    bank_item_id: Optional[int] = None
    question_type: QuestionType
    prompt: str
    marks: float
    payload: Dict[str, Any]

    model_config = {"from_attributes": True}


# --- Question Bank ---
class QuestionBankItemCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=120)
    question_type: QuestionType
    prompt: str = Field(min_length=1, max_length=4000)
    marks: float = Field(default=1.0, gt=0, le=100)
    payload: Dict[str, Any]

    @field_validator("subject", "topic", "prompt")
    @classmethod
    def clean_non_empty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_payload_by_type(self) -> "QuestionBankItemCreate":
        self.payload = validate_and_normalize_question_payload(self.question_type, self.payload or {})
        return self


class QuestionBankItemOut(BaseModel):
    id: int
    subject: str
    topic: str
    question_type: QuestionType
    prompt: str
    marks: float
    payload: Dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


class QuestionBankTopicGroup(BaseModel):
    topic: str
    count: int
    items: List[QuestionBankItemOut]


class QuestionBankSubjectGroup(BaseModel):
    subject: str
    total_count: int
    topics: List[QuestionBankTopicGroup]


class QuestionBankListResponse(BaseModel):
    total_count: int
    subjects: List[str]
    topics: List[str]
    groups: List[QuestionBankSubjectGroup]
    items: List[QuestionBankItemOut]


class BulkUploadBankResponse(BaseModel):
    imported_count: int
    items: List[QuestionBankItemOut]


class ParsedQuestionPreview(BaseModel):
    subject: str
    topic: str
    question_type: QuestionType
    prompt: str
    marks: float
    payload: Dict[str, Any]
    bank_item_id: Optional[int] = None


class ParseUploadQuestionsResponse(BaseModel):
    count: int
    saved_to_bank_count: int
    questions: List[ParsedQuestionPreview]


class QuizCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: Optional[str] = Field(default="", max_length=2000)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    passing_percentage: float = Field(default=50.0, ge=0, le=100)
    max_violations: int = Field(default=3, ge=1, le=10)
    shuffle_questions: bool = False
    show_answer: bool = False
    questions_to_ask: Optional[int] = Field(default=None, ge=1, le=5000)
    max_attempts: int = Field(default=1, ge=1, le=100)
    questions: List[QuestionIn] = Field(min_length=1)

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Quiz title cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_question_limit(self) -> "QuizCreate":
        if self.questions_to_ask is not None and self.questions_to_ask > len(self.questions):
            raise ValueError(
                f"Questions to ask ({self.questions_to_ask}) cannot exceed total questions in pool ({len(self.questions)})."
            )
        return self


class QuizUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    duration_minutes: Optional[int] = Field(default=None, ge=1, le=240)
    passing_percentage: Optional[float] = Field(default=None, ge=0, le=100)
    max_violations: Optional[int] = Field(default=None, ge=1, le=10)
    shuffle_questions: Optional[bool] = None
    show_answer: Optional[bool] = None
    questions_to_ask: Optional[int] = Field(default=None, ge=1, le=5000)
    max_attempts: Optional[int] = Field(default=None, ge=1, le=100)
    questions: Optional[List[QuestionIn]] = Field(default=None, min_length=1)


class QuizSummaryOut(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    duration_minutes: int
    passing_percentage: float
    max_violations: int
    shuffle_questions: bool
    show_answer: bool = False
    questions_to_ask: Optional[int] = None
    effective_question_count: int
    max_attempts: int
    question_count: int
    total_marks: float
    assigned_count: int
    completed_count: int
    created_at: datetime


class QuizDetailOut(QuizSummaryOut):
    questions: List[QuestionOut]


# --- Assignments ---
class AssignQuizRequest(BaseModel):
    student_ids: List[int] = Field(min_length=1)
    due_at: Optional[datetime] = None


class AssignmentOut(BaseModel):
    id: int
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    status: str
    due_at: Optional[datetime] = None
    assigned_at: datetime


class AssignQuizResponse(BaseModel):
    created: List[AssignmentOut]
    already_assigned_student_ids: List[int]


# --- Results & Analytics ---
class ViolationLogOut(BaseModel):
    id: int
    violation_type: str
    details: Optional[str] = None
    occurred_at: datetime

    model_config = {"from_attributes": True}


class AttemptResultRow(BaseModel):
    row_key: str
    assignment_id: int
    attempt_id: Optional[int] = None
    attempt_number: Optional[int] = None
    max_attempts: int = 1
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    student_phone: Optional[str] = None
    assignment_status: str
    attempt_status: Optional[str] = None
    score: Optional[float] = None
    max_score: Optional[float] = None
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int = 0
    started_at: Optional[datetime] = None
    submitted_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None


class AttemptDetailOut(BaseModel):
    attempt_id: int
    attempt_number: int
    max_attempts: int
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    student_phone: Optional[str] = None
    status: str
    score: Optional[float] = None
    max_score: float
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int
    max_violations: int
    started_at: datetime
    submitted_at: Optional[datetime] = None
    graded_details: List[Dict[str, Any]]
    violations: List[ViolationLogOut]


class QuizResultsResponse(BaseModel):
    quiz: QuizSummaryOut
    summary: Dict[str, Any]
    results: List[AttemptResultRow]


class StudentResultsResponse(BaseModel):
    student: StudentOut
    summary: Dict[str, Any]
    results: List[AttemptResultRow]
