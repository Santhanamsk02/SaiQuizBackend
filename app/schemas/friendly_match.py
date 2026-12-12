from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class FriendlyMatchSummaryOut(BaseModel):
    gold_count: int = 0
    silver_count: int = 0
    bronze_count: int = 0
    loss_count: int = 0
    total_matches: int = 0
    wins_count: int = 0
    podium_count: int = 0
    win_streak: int = 0
    best_streak: int = 0
    rating_points: int = 0
    global_rank: Optional[int] = None
    total_ranked_players: int = 0
    tier_label: str = "Challenger"


class FriendlyMatchMetaTopicOut(BaseModel):
    topic: str
    total: int = 0
    easy: int = 0
    medium: int = 0
    hard: int = 0


class FriendlyMatchQuestionPoolItemOut(BaseModel):
    id: int
    question_type: Literal["coding", "sql"]
    topic: str
    difficulty: Literal["Easy", "Medium", "Hard"]


class FriendlyMatchMetaOut(BaseModel):
    coding_topics: List[FriendlyMatchMetaTopicOut] = Field(default_factory=list)
    sql_topics: List[FriendlyMatchMetaTopicOut] = Field(default_factory=list)
    coding_total: int = 0
    sql_total: int = 0
    question_pool: List[FriendlyMatchQuestionPoolItemOut] = Field(default_factory=list)
    my_summary: FriendlyMatchSummaryOut


class OnlineStudentOut(BaseModel):
    id: int
    name: str
    is_online: bool = False
    last_seen_at: Optional[datetime] = None
    gold_count: int = 0
    silver_count: int = 0
    bronze_count: int = 0
    total_matches: int = 0
    total_solved: int = 0


class FriendlyMatchInviteCardOut(BaseModel):
    match_id: int
    match_code: str
    title: str
    creator_id: int
    creator_name: str
    question_mode: str
    difficulties: List[str] = Field(default_factory=list)
    total_questions: int = 0
    coding_count: int = 0
    sql_count: int = 0
    duration_minutes: int = 20
    joined_count: int = 1
    max_players: int = 4
    status: str = "waiting"
    created_at: datetime


class FriendlyMatchPresenceOut(BaseModel):
    online_count: int = 0
    pending_invites: List[FriendlyMatchInviteCardOut] = Field(default_factory=list)
    active_matches: List[FriendlyMatchInviteCardOut] = Field(default_factory=list)


class FriendlyMatchCreateRequest(BaseModel):
    title: str = Field(default="Friendly Arena Match", min_length=2, max_length=160)
    question_mode: Literal["coding", "sql", "both"] = "coding"
    difficulties: List[Literal["Easy", "Medium", "Hard"]] = Field(
        default_factory=lambda: ["Easy", "Medium"]
    )
    coding_topics: List[str] = Field(default_factory=list)
    sql_topics: List[str] = Field(default_factory=list)
    coding_count: int = Field(default=1, ge=0, le=10)
    sql_count: int = Field(default=0, ge=0, le=10)
    duration_minutes: int = Field(default=20, ge=5, le=180)
    invited_student_ids: List[int] = Field(default_factory=list, max_length=3)


class FriendlyMatchInviteRequest(BaseModel):
    student_ids: List[int] = Field(..., min_length=1, max_length=3)


class FriendlyMatchRespondRequest(BaseModel):
    action: Literal["accept", "decline"]


class FriendlyMatchJoinByCodeRequest(BaseModel):
    match_code: str = Field(..., min_length=3, max_length=16)


class FriendlyMatchSubmitRequest(BaseModel):
    code: str = ""
    passed_count: int = Field(default=0, ge=0)
    total_count: int = Field(default=0, ge=0)
    elapsed_seconds: int = Field(default=0, ge=0)


class FriendlyMatchParticipantOut(BaseModel):
    student_id: int
    name: str
    is_online: bool = False
    is_creator: bool = False
    is_me: bool = False
    invite_status: str  # "joined" | "invited" | "declined" | "left"
    solved_question_ids: List[int] = Field(default_factory=list)
    solved_count: int = 0
    total_questions: int = 0
    all_solved_at: Optional[datetime] = None
    finish_rank: Optional[int] = None
    medal: Optional[str] = None  # "gold" | "silver" | "bronze" | "lost"
    elapsed_seconds: int = 0
    joined_at: Optional[datetime] = None


class FriendlyMatchQuestionOut(BaseModel):
    id: int
    order_index: int
    question_type: str  # "coding" | "sql"
    subject: str
    topic: str
    difficulty: str
    recommended_minutes: int
    marks: float
    prompt: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    my_progress: Dict[str, Any] = Field(default_factory=dict)


class FriendlyMatchDetailOut(BaseModel):
    id: int
    match_code: str
    title: str
    creator_id: int
    creator_name: str
    question_mode: str
    difficulties: List[str] = Field(default_factory=list)
    coding_topics: List[str] = Field(default_factory=list)
    sql_topics: List[str] = Field(default_factory=list)
    coding_count: int = 0
    sql_count: int = 0
    duration_minutes: int = 20
    max_players: int = 4
    status: str  # "waiting" | "in_progress" | "completed" | "cancelled"
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    remaining_seconds: int = 0
    created_at: datetime
    is_creator: bool = False
    my_invite_status: str = "joined"
    my_medal: Optional[str] = None
    my_finish_rank: Optional[int] = None
    participants: List[FriendlyMatchParticipantOut] = Field(default_factory=list)
    questions: List[FriendlyMatchQuestionOut] = Field(default_factory=list)


class FriendlyMatchHistoryEntryOut(BaseModel):
    match_id: int
    match_code: str
    title: str
    question_mode: str
    difficulties: List[str] = Field(default_factory=list)
    coding_count: int = 0
    sql_count: int = 0
    total_questions: int = 0
    duration_minutes: int = 20
    player_count: int = 0
    my_rank: Optional[int] = None
    my_medal: Optional[str] = None
    my_solved_count: int = 0
    my_elapsed_seconds: int = 0
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    participants: List[FriendlyMatchParticipantOut] = Field(default_factory=list)


class FriendlyMatchLeaderboardEntryOut(BaseModel):
    rank: int
    student_id: int
    name: str
    is_online: bool = False
    is_current_user: bool = False
    tier_label: str = "Challenger"
    rating_points: int = 0
    gold_count: int = 0
    silver_count: int = 0
    bronze_count: int = 0
    loss_count: int = 0
    total_matches: int = 0
    wins_count: int = 0
    win_streak: int = 0
    best_streak: int = 0


class FriendlyMatchHistoryResponse(BaseModel):
    summary: FriendlyMatchSummaryOut
    matches: List[FriendlyMatchHistoryEntryOut] = Field(default_factory=list)
    leaderboard: List[FriendlyMatchLeaderboardEntryOut] = Field(default_factory=list)


class FriendlyMatchMessageCreateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=1000)


class FriendlyMatchTypingRequest(BaseModel):
    scope: Literal["chat", "code"] = "chat"
    is_typing: bool = True


class FriendlyMatchMessageOut(BaseModel):
    id: int
    match_id: int
    student_id: Optional[int] = None
    sender_name: str
    message_type: str = "chat"
    content: str
    meta: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class FriendlyMatchTypingUserOut(BaseModel):
    student_id: int
    name: str
    scope: str = "chat"  # "chat" | "code"
    updated_at: datetime


class FriendlyMatchVoiceStateOut(BaseModel):
    student_id: int
    name: str
    in_voice: bool = False
    muted: bool = True
    speaking: bool = False


class FriendlyMatchCommsStateOut(BaseModel):
    messages: List[FriendlyMatchMessageOut] = Field(default_factory=list)
    typing_users: List[FriendlyMatchTypingUserOut] = Field(default_factory=list)
    voice_states: List[FriendlyMatchVoiceStateOut] = Field(default_factory=list)
