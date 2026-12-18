from sqlalchemy import func, inspect, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import Base, SessionLocal, engine
from app.models.entities import (  # noqa: F401
    ChatSummary,
    CustomMilestone,
    DailyProgress,
    FriendlyMatch,
    FriendlyMatchMessage,
    FriendlyMatchParticipant,
    HintLadderProgress,
    MoodLog,
    PracticeTopicOrder,
    Reflection,
    RevisionCard,
    Roadmap,
    SingaariChatMessageRow,
    SingaariChatSession,
    SingaariFeedback,
    SingaariSetting,
    SpacedRepetitionItem,
    StreakRecord,
    StudyPlan,
    TourProgress,
    User,
    UserGoal,
    XpBadgeRecord,
)


def _ensure_missing_columns() -> None:
    """Safely add newly introduced columns to existing dev SQLite / Postgres tables."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    is_sqlite = engine.dialect.name == "sqlite"

    migrations = {
        "users": [
            ("last_seen_at", "DATETIME" if is_sqlite else "TIMESTAMPTZ"),
        ],
        "quizzes": [
            ("questions_to_ask", "INTEGER"),
            ("max_attempts", "INTEGER NOT NULL DEFAULT 1"),
            ("show_answer", "BOOLEAN NOT NULL DEFAULT 0" if is_sqlite else "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("is_course_quiz", "BOOLEAN NOT NULL DEFAULT 0" if is_sqlite else "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("sections", "TEXT NOT NULL DEFAULT '[]'" if is_sqlite else "JSONB NOT NULL DEFAULT '[]'::jsonb"),
        ],
        "questions": [
            ("bank_item_id", "INTEGER"),
            ("section_id", "VARCHAR(64)"),
        ],
        "question_bank": [
            ("is_practice", "BOOLEAN NOT NULL DEFAULT 1" if is_sqlite else "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("practice_order", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "quiz_attempts": [
            ("attempt_number", "INTEGER NOT NULL DEFAULT 1"),
            ("locked_answers", "TEXT NOT NULL DEFAULT '{}'" if is_sqlite else "JSONB NOT NULL DEFAULT '{}'::jsonb"),
            ("section_map", "TEXT NOT NULL DEFAULT '{}'" if is_sqlite else "JSONB NOT NULL DEFAULT '{}'::jsonb"),
            ("paused_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ("timer_paused_at", "DATETIME" if is_sqlite else "TIMESTAMPTZ"),
        ],
        "courses": [
            ("thumbnail_url", "TEXT"),
            ("learning_objectives", "TEXT NOT NULL DEFAULT '[]'" if is_sqlite else "JSONB NOT NULL DEFAULT '[]'::jsonb"),
            ("prerequisites", "TEXT NOT NULL DEFAULT '[]'" if is_sqlite else "JSONB NOT NULL DEFAULT '[]'::jsonb"),
            ("tags", "TEXT NOT NULL DEFAULT '[]'" if is_sqlite else "JSONB NOT NULL DEFAULT '[]'::jsonb"),
        ],
        "course_topics": [
            ("is_published", "BOOLEAN NOT NULL DEFAULT 1" if is_sqlite else "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("quiz_id", "INTEGER"),
        ],
        "course_subtopics": [
            ("is_published", "BOOLEAN NOT NULL DEFAULT 1" if is_sqlite else "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("quiz_id", "INTEGER"),
        ],
        "singaari_settings": [
            ("nickname", "VARCHAR(80)"),
            ("chat_enabled", "BOOLEAN NOT NULL DEFAULT 1" if is_sqlite else "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("equipped_outfit", "VARCHAR(40) NOT NULL DEFAULT 'classic_hoodie'"),
            ("equipped_accessory", "VARCHAR(40) NOT NULL DEFAULT 'pencil_bun'"),
        ],
    }

    with engine.begin() as conn:
        for table_name, cols in migrations.items():
            if table_name not in existing_tables:
                continue
            current_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, col_def in cols:
                if col_name not in current_cols:
                    if is_sqlite:
                        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))
                    else:
                        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_def}"))


def init_db() -> None:
    """Create tables if they do not exist and ensure a default admin account exists."""
    Base.metadata.create_all(bind=engine)
    _ensure_missing_columns()
    settings = get_settings()

    db: Session = SessionLocal()
    try:
        admin_email = settings.DEFAULT_ADMIN_EMAIL.strip().lower()
        existing_admin = db.query(User).filter(func.lower(User.email) == admin_email).first()
        if not existing_admin:
            admin_user = User(
                name=settings.DEFAULT_ADMIN_NAME,
                email=admin_email,
                phone=None,
                role="admin",
                password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD),
                is_active=True,
            )
            db.add(admin_user)
            db.commit()
    finally:
        db.close()
