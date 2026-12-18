from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class SingaariGoalOut(BaseModel):
    date_key: str
    java_target: int = 2
    sql_target: int = 2
    mcq_target: int = 0
    study_minutes_target: int = 0
    edit_count: int = 0
    can_edit: bool = True
    mood: Optional[str] = None
    is_set: bool = False


class SingaariProgressOut(BaseModel):
    date_key: str
    java_solved: int = 0
    sql_solved: int = 0
    mcq_solved: int = 0
    study_minutes: int = 0
    java_attempts: int = 0
    sql_attempts: int = 0
    mcq_attempts: int = 0
    mcq_correct: int = 0
    errors_count: int = 0
    matches_won: int = 0
    matches_lost: int = 0
    goal_completed_celebrated: bool = False
    is_goal_complete: bool = False
    completion_pct: int = 0


class SingaariStreakOut(BaseModel):
    current_streak: int = 0
    longest_streak: int = 0
    last_active_date: Optional[str] = None
    freeze_available: bool = True
    freeze_used_dates: List[str] = Field(default_factory=list)
    missed_yesterday: bool = False
    active_today: bool = False


class SingaariBadgeOut(BaseModel):
    id: str
    name: str
    description: str
    icon: str
    unlocked: bool = False
    unlocked_at: Optional[str] = None


class SingaariXpOut(BaseModel):
    total_xp: int = 0
    level: int = 1
    xp_in_level: int = 0
    xp_for_next_level: int = 150
    total_problems_solved: int = 0
    badges: List[SingaariBadgeOut] = Field(default_factory=list)


class SingaariSettingsOut(BaseModel):
    nickname: Optional[str] = None
    tanglish_enabled: bool = False
    nudge_frequency: Literal["high", "normal", "low", "off"] = "normal"
    chat_enabled: bool = True
    sound_enabled: bool = False
    avatar_hidden: bool = False
    browser_notifications: bool = False
    equipped_outfit: str = "classic_hoodie"
    equipped_accessory: str = "pencil_bun"
    snoozed_date: Optional[str] = None
    tour_status: Literal["not_started", "in_progress", "completed", "dismissed"] = "not_started"
    tour_step: int = 0
    welcome_seen: bool = False
    last_goal_prompt_date: Optional[str] = None
    last_weekly_summary_week: Optional[str] = None
    last_nudge_at: Optional[str] = None


class SingaariSmartDefaultsOut(BaseModel):
    java_suggested: int = 2
    sql_suggested: int = 2
    mcq_suggested: int = 5
    avg_java_7d: float = 0.0
    avg_sql_7d: float = 0.0
    avg_mcq_7d: float = 0.0


class SingaariRecommendationOut(BaseModel):
    kind: Literal["java", "sql", "mcq", "roadmap", "match"]
    title: str
    subtitle: str
    to: str


class SingaariWeeklySummaryOut(BaseModel):
    week_key: str
    start_date: str
    end_date: str
    total_solved: int = 0
    java_solved: int = 0
    sql_solved: int = 0
    mcq_solved: int = 0
    accuracy_pct: int = 0
    best_day: Optional[str] = None
    best_day_count: int = 0
    current_streak: int = 0
    focus_area: str = "Keep practicing a mix of Java and SQL!"


class SingaariStateResponse(BaseModel):
    goal: SingaariGoalOut
    progress: SingaariProgressOut
    streak: SingaariStreakOut
    xp: SingaariXpOut
    settings: SingaariSettingsOut
    smart_defaults: SingaariSmartDefaultsOut
    recommendations: List[SingaariRecommendationOut] = Field(default_factory=list)
    weekly_summary: SingaariWeeklySummaryOut


class SingaariGoalUpdateRequest(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    java_target: int = Field(..., ge=0, le=50)
    sql_target: int = Field(..., ge=0, le=50)
    mcq_target: int = Field(0, ge=0, le=100)
    study_minutes_target: int = Field(0, ge=0, le=600)


class SingaariMoodRequest(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    mood: Literal["happy", "neutral", "tired"]


class SingaariSettingsPatchRequest(BaseModel):
    nickname: Optional[str] = Field(None, max_length=80)
    tanglish_enabled: Optional[bool] = None
    nudge_frequency: Optional[Literal["high", "normal", "low", "off"]] = None
    chat_enabled: Optional[bool] = None
    sound_enabled: Optional[bool] = None
    avatar_hidden: Optional[bool] = None
    browser_notifications: Optional[bool] = None
    equipped_outfit: Optional[str] = Field(None, max_length=40)
    equipped_accessory: Optional[str] = Field(None, max_length=40)
    snoozed_date: Optional[str] = None
    tour_status: Optional[Literal["not_started", "in_progress", "completed", "dismissed"]] = None
    tour_step: Optional[int] = Field(None, ge=0, le=20)
    welcome_seen: Optional[bool] = None
    last_goal_prompt_date: Optional[str] = None
    last_weekly_summary_week: Optional[str] = None
    touch_nudge: Optional[bool] = None


class SingaariChatContext(BaseModel):
    first_name: Optional[str] = Field(None, max_length=80)
    current_page: Optional[str] = Field(None, max_length=120)
    time_of_day: Optional[str] = Field(None, max_length=40)
    goal_summary: Optional[str] = Field(None, max_length=240)
    streak_days: Optional[int] = Field(None, ge=0, le=5000)
    mood: Optional[str] = Field(None, max_length=20)
    problem_title: Optional[str] = Field(None, max_length=200)
    problem_statement: Optional[str] = Field(None, max_length=2500)
    problem_type: Optional[str] = Field(None, max_length=20)
    problem_topic: Optional[str] = Field(None, max_length=120)
    schema_summary: Optional[str] = Field(None, max_length=1800)
    attached_code: Optional[str] = Field(None, max_length=4000)
    code_language: Optional[str] = Field(None, max_length=20)
    last_error: Optional[str] = Field(None, max_length=1000)


class SingaariChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2000)
    created_at: Optional[str] = None


class SingaariChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1500)
    language: Literal["en", "ta"] = "en"
    explain_level: Optional[Literal["simple", "normal", "interview"]] = None
    context: Optional[SingaariChatContext] = None
    history: Optional[List[SingaariChatMessage]] = None
    stream: bool = True


class SingaariChatHistoryResponse(BaseModel):
    summary_text: str = ""
    messages: List[SingaariChatMessage] = Field(default_factory=list)


class SingaariWeeklyMessageResponse(BaseModel):
    message: str
    source: Literal["llm", "template"] = "template"


class SingaariEventRequest(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    tz_offset: int = 0  # minutes from JS Date.getTimezoneOffset()
    event_type: Literal[
        "java_run_error",
        "sql_run_error",
        "tests_failed",
        "java_run_ok",
        "sql_run_ok",
        "java_solved",
        "sql_solved",
        "mcq_completed",
        "match_win",
        "match_loss",
        "tour_completed",
        "study_minute_tick",
        "goal_celebrated",
    ]
    attempts_count: int = Field(1, ge=1, le=999)
    is_correct: bool = True
    meta: Dict = Field(default_factory=dict)


class SingaariEventResponse(BaseModel):
    xp_awarded: int = 0
    newly_unlocked_badges: List[SingaariBadgeOut] = Field(default_factory=list)
    goal_just_completed: bool = False
    state: SingaariStateResponse


class SingaariResetGoalRequest(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")


class SingaariFreezeRequest(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
