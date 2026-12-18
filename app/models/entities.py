from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.db.session import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    phone = Column(String(30), nullable=True, index=True)
    role = Column(String(20), nullable=False, index=True)  # "admin" | "student"
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    last_seen_at = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    created_quizzes = relationship("Quiz", back_populates="created_by", foreign_keys="Quiz.created_by_id")
    bank_items = relationship("QuestionBankItem", back_populates="created_by", foreign_keys="QuestionBankItem.created_by_id")
    assignments = relationship(
        "QuizAssignment",
        back_populates="student",
        foreign_keys="QuizAssignment.student_id",
        cascade="all, delete-orphan",
    )
    attempts = relationship(
        "QuizAttempt",
        back_populates="student",
        foreign_keys="QuizAttempt.student_id",
        cascade="all, delete-orphan",
    )


class QuestionBankItem(Base):
    __tablename__ = "question_bank"

    id = Column(Integer, primary_key=True, index=True)
    subject = Column(String(120), nullable=False, index=True)
    topic = Column(String(120), nullable=False, index=True)
    question_type = Column(String(20), nullable=False, index=True)  # "mcq" | "fillup" | "match" | "true_false"
    prompt = Column(Text, nullable=False)
    marks = Column(Float, nullable=False, default=1.0)
    is_practice = Column(Boolean, nullable=False, default=True, index=True)
    practice_order = Column(Integer, nullable=False, default=0)
    payload = Column(JSON, nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    created_by = relationship("User", back_populates="bank_items", foreign_keys=[created_by_id])


class Quiz(Base):
    __tablename__ = "quizzes"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    duration_minutes = Column(Integer, nullable=False, default=30)
    passing_percentage = Column(Float, nullable=False, default=50.0)
    max_violations = Column(Integer, nullable=False, default=3)
    shuffle_questions = Column(Boolean, nullable=False, default=False)
    show_answer = Column(Boolean, nullable=False, default=False)
    is_course_quiz = Column(Boolean, nullable=False, default=False, index=True)
    questions_to_ask = Column(Integer, nullable=True)  # None => ask all questions in pool
    max_attempts = Column(Integer, nullable=False, default=1)
    sections = Column(JSON, nullable=False, default=list)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    created_by = relationship("User", back_populates="created_quizzes", foreign_keys=[created_by_id])
    questions = relationship(
        "Question",
        back_populates="quiz",
        order_by="Question.order_index",
        cascade="all, delete-orphan",
    )
    assignments = relationship(
        "QuizAssignment",
        back_populates="quiz",
        cascade="all, delete-orphan",
    )
    attempts = relationship(
        "QuizAttempt",
        back_populates="quiz",
        cascade="all, delete-orphan",
    )


class Question(Base):
    __tablename__ = "questions"

    id = Column(Integer, primary_key=True, index=True)
    quiz_id = Column(Integer, ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False, index=True)
    bank_item_id = Column(Integer, ForeignKey("question_bank.id", ondelete="SET NULL"), nullable=True, index=True)
    section_id = Column(String(64), nullable=True, index=True)
    order_index = Column(Integer, nullable=False, default=0)
    question_type = Column(String(20), nullable=False)  # "mcq" | "fillup" | "match" | "true_false" | "coding"
    prompt = Column(Text, nullable=False)
    marks = Column(Float, nullable=False, default=1.0)
    payload = Column(JSON, nullable=False)

    quiz = relationship("Quiz", back_populates="questions")


class QuizAssignment(Base):
    __tablename__ = "quiz_assignments"
    __table_args__ = (UniqueConstraint("quiz_id", "student_id", name="uq_quiz_student_assignment"),)

    id = Column(Integer, primary_key=True, index=True)
    quiz_id = Column(Integer, ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    assigned_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    due_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(30), nullable=False, default="pending")  # "pending" | "in_progress" | "completed" | "terminated"
    assigned_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    quiz = relationship("Quiz", back_populates="assignments")
    student = relationship("User", back_populates="assignments", foreign_keys=[student_id])
    assigned_by = relationship("User", foreign_keys=[assigned_by_id])
    attempts = relationship(
        "QuizAttempt",
        back_populates="assignment",
        order_by="QuizAttempt.attempt_number",
        cascade="all, delete-orphan",
    )


class QuizAttempt(Base):
    __tablename__ = "quiz_attempts"
    __table_args__ = (
        UniqueConstraint("assignment_id", "attempt_number", name="uq_assignment_attempt_number"),
    )

    id = Column(Integer, primary_key=True, index=True)
    assignment_id = Column(
        Integer,
        ForeignKey("quiz_assignments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attempt_number = Column(Integer, nullable=False, default=1)
    quiz_id = Column(Integer, ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(30), nullable=False, default="in_progress")  # "in_progress" | "submitted" | "terminated_malpractice" | "timed_out"
    started_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    draft_answers = Column(JSON, nullable=False, default=dict)
    locked_answers = Column(JSON, nullable=False, default=dict)
    match_shuffles = Column(JSON, nullable=False, default=dict)
    question_order = Column(JSON, nullable=False, default=list)
    section_map = Column(JSON, nullable=False, default=dict)
    score = Column(Float, nullable=True)
    max_score = Column(Float, nullable=False, default=0.0)
    percentage = Column(Float, nullable=True)
    passed = Column(Boolean, nullable=True)
    violation_count = Column(Integer, nullable=False, default=0)
    paused_seconds = Column(Integer, nullable=False, default=0)
    timer_paused_at = Column(DateTime(timezone=True), nullable=True)
    graded_details = Column(JSON, nullable=True)

    assignment = relationship("QuizAssignment", back_populates="attempts")
    quiz = relationship("Quiz", back_populates="attempts")
    student = relationship("User", back_populates="attempts", foreign_keys=[student_id])
    violations = relationship(
        "ViolationLog",
        back_populates="attempt",
        order_by="ViolationLog.occurred_at",
        cascade="all, delete-orphan",
    )


class ViolationLog(Base):
    __tablename__ = "violation_logs"

    id = Column(Integer, primary_key=True, index=True)
    attempt_id = Column(Integer, ForeignKey("quiz_attempts.id", ondelete="CASCADE"), nullable=False, index=True)
    violation_type = Column(String(50), nullable=False)
    details = Column(String(255), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    attempt = relationship("QuizAttempt", back_populates="violations")


class CodingPracticeProgress(Base):
    __tablename__ = "coding_practice_progress"
    __table_args__ = (
        UniqueConstraint("student_id", "bank_item_id", name="uq_student_practice_bank_item"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    bank_item_id = Column(Integer, ForeignKey("question_bank.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="attempted")  # "attempted" | "solved"
    best_passed_count = Column(Integer, nullable=False, default=0)
    total_count = Column(Integer, nullable=False, default=0)
    last_code = Column(Text, nullable=True)
    attempts_count = Column(Integer, nullable=False, default=0)
    last_elapsed_seconds = Column(Integer, nullable=False, default=0)
    best_elapsed_seconds = Column(Integer, nullable=True)
    solved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")
    bank_item = relationship("QuestionBankItem")


class ObjectivePracticeProgress(Base):
    __tablename__ = "objective_practice_progress"
    __table_args__ = (
        UniqueConstraint("student_id", "bank_item_id", name="uq_student_objective_practice_bank_item"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    bank_item_id = Column(Integer, ForeignKey("question_bank.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="unanswered")  # "unanswered" | "attempted" | "solved" | "revisit"
    last_answer = Column(JSON, nullable=True)
    is_correct = Column(Boolean, nullable=False, default=False)
    earned_marks = Column(Float, nullable=False, default=0.0)
    attempts_count = Column(Integer, nullable=False, default=0)
    solved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")
    bank_item = relationship("QuestionBankItem")


class Course(Base):
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    subtitle = Column(String(300), nullable=True)
    description = Column(Text, nullable=True)
    thumbnail_url = Column(Text, nullable=True)
    category = Column(String(120), nullable=False, default="General", index=True)
    difficulty = Column(String(30), nullable=False, default="Beginner")
    learning_objectives = Column(JSON, nullable=False, default=list)
    prerequisites = Column(JSON, nullable=False, default=list)
    tags = Column(JSON, nullable=False, default=list)
    estimated_hours = Column(Float, nullable=False, default=2.0)
    is_published = Column(Boolean, nullable=False, default=True, index=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    created_by = relationship("User", foreign_keys=[created_by_id])
    topics = relationship(
        "CourseTopic",
        back_populates="course",
        order_by="CourseTopic.order_index",
        cascade="all, delete-orphan",
    )


class CourseTopic(Base):
    __tablename__ = "course_topics"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    order_index = Column(Integer, nullable=False, default=0)
    is_published = Column(Boolean, nullable=False, default=True, index=True)
    content_blocks = Column(JSON, nullable=False, default=list)
    attached_questions = Column(JSON, nullable=False, default=list)
    quiz_id = Column(Integer, ForeignKey("quizzes.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    course = relationship("Course", back_populates="topics")
    quiz = relationship("Quiz", foreign_keys=[quiz_id])
    subtopics = relationship(
        "CourseSubtopic",
        back_populates="topic",
        order_by="CourseSubtopic.order_index",
        cascade="all, delete-orphan",
    )


class CourseSubtopic(Base):
    __tablename__ = "course_subtopics"

    id = Column(Integer, primary_key=True, index=True)
    topic_id = Column(Integer, ForeignKey("course_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    order_index = Column(Integer, nullable=False, default=0)
    is_published = Column(Boolean, nullable=False, default=True, index=True)
    content_blocks = Column(JSON, nullable=False, default=list)
    attached_questions = Column(JSON, nullable=False, default=list)
    quiz_id = Column(Integer, ForeignKey("quizzes.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    topic = relationship("CourseTopic", back_populates="subtopics")
    quiz = relationship("Quiz", foreign_keys=[quiz_id])


class CourseUnitProgress(Base):
    __tablename__ = "course_unit_progress"
    __table_args__ = (
        UniqueConstraint("student_id", "unit_type", "unit_id", name="uq_student_course_unit_progress"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True)
    unit_type = Column(String(20), nullable=False)  # "topic" | "subtopic"
    unit_id = Column(Integer, nullable=False)
    is_completed = Column(Boolean, nullable=False, default=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")
    course = relationship("Course")


class CourseCompletion(Base):
    __tablename__ = "course_completions"
    __table_args__ = (
        UniqueConstraint("student_id", "course_id", name="uq_student_course_completion"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True)
    is_completed = Column(Boolean, nullable=False, default=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    student = relationship("User")
    course = relationship("Course")


class Roadmap(Base):
    __tablename__ = "roadmaps"

    id = Column(Integer, primary_key=True, index=True)
    track = Column(String(30), nullable=False, unique=True, index=True)  # "coding" | "sql"
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    is_published = Column(Boolean, nullable=False, default=True, index=True)
    nodes = Column(JSON, nullable=False, default=list)
    edges = Column(JSON, nullable=False, default=list)
    updated_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    updated_by = relationship("User")


class FriendlyMatch(Base):
    __tablename__ = "friendly_matches"

    id = Column(Integer, primary_key=True, index=True)
    match_code = Column(String(16), nullable=False, unique=True, index=True)
    title = Column(String(160), nullable=False, default="Friendly Arena Match")
    creator_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    question_mode = Column(String(16), nullable=False, default="coding")  # "coding" | "sql" | "both"
    difficulties = Column(JSON, nullable=False, default=list)  # ["Easy", "Medium", "Hard"]
    coding_topics = Column(JSON, nullable=False, default=list)
    sql_topics = Column(JSON, nullable=False, default=list)
    coding_count = Column(Integer, nullable=False, default=0)
    sql_count = Column(Integer, nullable=False, default=0)
    duration_minutes = Column(Integer, nullable=False, default=20)
    max_players = Column(Integer, nullable=False, default=4)
    question_ids = Column(JSON, nullable=False, default=list)  # Ordered list[int]
    status = Column(String(24), nullable=False, default="waiting", index=True)  # "waiting" | "in_progress" | "completed" | "cancelled"
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    creator = relationship("User", foreign_keys=[creator_id])
    participants = relationship(
        "FriendlyMatchParticipant",
        back_populates="match",
        order_by="FriendlyMatchParticipant.id",
        cascade="all, delete-orphan",
    )


class FriendlyMatchParticipant(Base):
    __tablename__ = "friendly_match_participants"
    __table_args__ = (
        UniqueConstraint("match_id", "student_id", name="uq_friendly_match_participant"),
    )

    id = Column(Integer, primary_key=True, index=True)
    match_id = Column(Integer, ForeignKey("friendly_matches.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    invite_status = Column(String(24), nullable=False, default="invited")  # "joined" | "invited" | "declined" | "left"
    solved_question_ids = Column(JSON, nullable=False, default=list)
    question_progress = Column(JSON, nullable=False, default=dict)
    solved_count = Column(Integer, nullable=False, default=0)
    total_questions = Column(Integer, nullable=False, default=0)
    all_solved_at = Column(DateTime(timezone=True), nullable=True)
    finish_rank = Column(Integer, nullable=True)  # 1 | 2 | 3 | 4
    medal = Column(String(16), nullable=True)  # "gold" | "silver" | "bronze" | "lost"
    elapsed_seconds = Column(Integer, nullable=False, default=0)
    joined_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    match = relationship("FriendlyMatch", back_populates="participants")
    student = relationship("User", foreign_keys=[student_id])


class FriendlyMatchMessage(Base):
    __tablename__ = "friendly_match_messages"

    id = Column(Integer, primary_key=True, index=True)
    match_id = Column(Integer, ForeignKey("friendly_matches.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    sender_name = Column(String(150), nullable=False)
    message_type = Column(String(24), nullable=False, default="chat")  # "chat" | "problem_solved" | "podium" | "system"
    content = Column(Text, nullable=False)
    meta = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    match = relationship("FriendlyMatch")
    student = relationship("User")


class PracticeTopicOrder(Base):
    __tablename__ = "practice_topic_orders"
    __table_args__ = (
        UniqueConstraint("question_type", "topic_key", name="uq_practice_topic_order_type_key"),
    )

    id = Column(Integer, primary_key=True, index=True)
    question_type = Column(String(20), nullable=False, index=True)  # "coding" | "sql"
    topic_key = Column(String(120), nullable=False)
    topic_name = Column(String(120), nullable=False)
    order_index = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class UserGoal(Base):
    __tablename__ = "user_goals"
    __table_args__ = (
        UniqueConstraint("student_id", "date_key", name="uq_user_goal_student_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date_key = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD in student's local TZ
    java_target = Column(Integer, nullable=False, default=2)
    sql_target = Column(Integer, nullable=False, default=2)
    mcq_target = Column(Integer, nullable=False, default=0)
    study_minutes_target = Column(Integer, nullable=False, default=0)
    edit_count = Column(Integer, nullable=False, default=0)
    mood = Column(String(20), nullable=True)  # "happy" | "neutral" | "tired"
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class DailyProgress(Base):
    __tablename__ = "daily_progress"
    __table_args__ = (
        UniqueConstraint("student_id", "date_key", name="uq_daily_progress_student_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date_key = Column(String(10), nullable=False, index=True)
    java_solved = Column(Integer, nullable=False, default=0)
    sql_solved = Column(Integer, nullable=False, default=0)
    mcq_solved = Column(Integer, nullable=False, default=0)
    study_minutes = Column(Integer, nullable=False, default=0)
    java_attempts = Column(Integer, nullable=False, default=0)
    sql_attempts = Column(Integer, nullable=False, default=0)
    mcq_attempts = Column(Integer, nullable=False, default=0)
    mcq_correct = Column(Integer, nullable=False, default=0)
    errors_count = Column(Integer, nullable=False, default=0)
    matches_won = Column(Integer, nullable=False, default=0)
    matches_lost = Column(Integer, nullable=False, default=0)
    goal_completed_celebrated = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class StreakRecord(Base):
    __tablename__ = "streaks"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    current_streak = Column(Integer, nullable=False, default=0)
    longest_streak = Column(Integer, nullable=False, default=0)
    last_active_date = Column(String(10), nullable=True)
    freeze_week_key = Column(String(12), nullable=True)
    freeze_used_dates = Column(JSON, nullable=False, default=list)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class XpBadgeRecord(Base):
    __tablename__ = "xp_badges"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    total_xp = Column(Integer, nullable=False, default=0)
    level = Column(Integer, nullable=False, default=1)
    badges = Column(JSON, nullable=False, default=list)
    total_java_runs = Column(Integer, nullable=False, default=0)
    total_sql_runs = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class SingaariSetting(Base):
    __tablename__ = "singaari_settings"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    nickname = Column(String(80), nullable=True)
    tanglish_enabled = Column(Boolean, nullable=False, default=False)
    nudge_frequency = Column(String(16), nullable=False, default="normal")  # "high" | "normal" | "low" | "off"
    chat_enabled = Column(Boolean, nullable=False, default=True)
    sound_enabled = Column(Boolean, nullable=False, default=False)
    avatar_hidden = Column(Boolean, nullable=False, default=False)
    browser_notifications = Column(Boolean, nullable=False, default=False)
    equipped_outfit = Column(String(40), nullable=False, default="classic_hoodie")
    equipped_accessory = Column(String(40), nullable=False, default="pencil_bun")
    snoozed_date = Column(String(10), nullable=True)
    tour_status = Column(String(20), nullable=False, default="not_started")
    tour_step = Column(Integer, nullable=False, default=0)
    welcome_seen = Column(Boolean, nullable=False, default=False)
    last_goal_prompt_date = Column(String(10), nullable=True)
    last_weekly_summary_week = Column(String(12), nullable=True)
    last_nudge_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class TourProgress(Base):
    __tablename__ = "tour_progress"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    status = Column(String(20), nullable=False, default="not_started")  # "not_started" | "in_progress" | "completed" | "dismissed"
    current_step = Column(Integer, nullable=False, default=0)
    completed_steps = Column(JSON, nullable=False, default=list)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class ChatSummary(Base):
    __tablename__ = "chat_summary"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    summary_text = Column(Text, nullable=False, default="")
    recent_messages = Column(JSON, nullable=False, default=list)  # Last 12 messages {role, content, created_at}
    preferences = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")


class MoodLog(Base):
    __tablename__ = "mood_log"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date_key = Column(String(10), nullable=False, index=True)
    mood = Column(String(20), nullable=False)  # "happy" | "neutral" | "tired"
    note = Column(String(200), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    student = relationship("User")


class SingaariChatSession(Base):
    __tablename__ = "singaari_chat_sessions"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date_key = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD local day bucket
    title = Column(String(140), nullable=False, default="New Study Chat")
    language = Column(String(12), nullable=False, default="en")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)

    student = relationship("User")
    messages = relationship(
        "SingaariChatMessageRow",
        back_populates="session",
        order_by="SingaariChatMessageRow.id",
        cascade="all, delete-orphan",
    )


class SingaariChatMessageRow(Base):
    __tablename__ = "singaari_chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("singaari_chat_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(20), nullable=False)  # "user" | "assistant"
    content = Column(Text, nullable=False)
    meta = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    session = relationship("SingaariChatSession", back_populates="messages")


class RevisionCard(Base):
    __tablename__ = "revision_cards"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    source_type = Column(String(30), nullable=False, default="java")  # "java" | "sql" | "mcq" | "concept"
    bank_item_id = Column(Integer, nullable=True, index=True)
    topic = Column(String(120), nullable=False, default="General")
    front = Column(Text, nullable=False)
    back = Column(Text, nullable=False)
    tag = Column(String(40), nullable=False, default="Review")  # "Review" | "Quick revisit"
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    student = relationship("User")


class SpacedRepetitionItem(Base):
    __tablename__ = "spaced_repetition_queue"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    card_id = Column(Integer, ForeignKey("revision_cards.id", ondelete="CASCADE"), nullable=False, index=True)
    interval_days = Column(Integer, nullable=False, default=1)  # 1 | 3 | 7
    due_date = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    review_count = Column(Integer, nullable=False, default=0)
    last_reviewed_at = Column(DateTime(timezone=True), nullable=True)
    is_mastered = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    card = relationship("RevisionCard")


class HintLadderProgress(Base):
    __tablename__ = "hint_ladder_progress"
    __table_args__ = (
        UniqueConstraint("student_id", "bank_item_id", name="uq_hint_ladder_student_item"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    bank_item_id = Column(Integer, ForeignKey("question_bank.id", ondelete="CASCADE"), nullable=False, index=True)
    max_level_unlocked = Column(Integer, nullable=False, default=0)  # 0 | 1 | 2 | 3
    solution_viewed = Column(Boolean, nullable=False, default=False)
    hints_cache = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class StudyPlan(Base):
    __tablename__ = "study_plans"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(160), nullable=False)
    focus_track = Column(String(30), nullable=False, default="both")  # "java" | "sql" | "mcq" | "both"
    target_date = Column(String(10), nullable=True)
    items = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class Reflection(Base):
    __tablename__ = "reflections"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date_key = Column(String(10), nullable=False, index=True)
    learned_note = Column(Text, nullable=False, default="")
    stuck_note = Column(Text, nullable=False, default="")
    next_step_note = Column(Text, nullable=False, default="")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class SingaariFeedback(Base):
    __tablename__ = "singaari_feedback"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    category = Column(String(32), nullable=False, default="general")  # "general" | "helpful" | "bug" | "tone"
    rating = Column(Integer, nullable=False, default=5)
    comment = Column(Text, nullable=False, default="")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class CustomMilestone(Base):
    __tablename__ = "custom_milestones"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(140), nullable=False)
    target_metric = Column(String(32), nullable=False, default="total_solved")  # "total_solved" | "streak" | "xp"
    target_value = Column(Integer, nullable=False, default=10)
    is_achieved = Column(Boolean, nullable=False, default=False)
    achieved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
