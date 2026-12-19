from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import require_admin, require_student
from app.db.session import get_db
from app.models.entities import (
    ChatSummary,
    CodingPracticeProgress,
    DailyProgress,
    FriendlyMatchParticipant,
    MoodLog,
    ObjectivePracticeProgress,
    QuestionBankItem,
    SingaariSetting,
    StreakRecord,
    TourProgress,
    User,
    UserGoal,
    XpBadgeRecord,
)
from app.schemas.singaari import (
    SingaariBadgeOut,
    SingaariChatHistoryResponse,
    SingaariChatMessage,
    SingaariChatRequest,
    SingaariEventRequest,
    SingaariEventResponse,
    SingaariFreezeRequest,
    SingaariGoalOut,
    SingaariGoalUpdateRequest,
    SingaariMoodRequest,
    SingaariProgressOut,
    SingaariRecommendationOut,
    SingaariResetGoalRequest,
    SingaariSettingsOut,
    SingaariSettingsPatchRequest,
    SingaariSmartDefaultsOut,
    SingaariStateResponse,
    SingaariStreakOut,
    SingaariWeeklyMessageResponse,
    SingaariWeeklySummaryOut,
    SingaariXpOut,
)
from app.services.llm_gateway import (
    AllKeysExhaustedError,
    RateLimitExceededError,
    get_llm_gateway,
)
from app.services.llm_gateway.base import LLMMessage, LLMProviderError, LLMRequest
from app.services.singaari_prompt import build_singaari_system_prompt
from app.services.singaari_sanitizer import extract_emotion_tag, sanitize_singaari_text

router = APIRouter(prefix="/student/singaari", tags=["Singaari Study Buddy"])
admin_router = APIRouter(prefix="/admin/singaari", tags=["Singaari Admin"])

XP_PER_LEVEL = 150

BADGE_CATALOG: List[Dict[str, str]] = [
    {"id": "tour_completed", "name": "Tour Completed", "description": "Finished the Singaari welcome tour.", "icon": "compass"},
    {"id": "first_run", "name": "First Run", "description": "Ran your first Java program.", "icon": "code"},
    {"id": "sql_starter", "name": "SQL Starter", "description": "Ran your first SQL query.", "icon": "database"},
    {"id": "streak_3", "name": "3-Day Streak", "description": "Practiced 3 days in a row.", "icon": "flame"},
    {"id": "streak_7", "name": "7-Day Streak", "description": "One full week of consistent learning!", "icon": "flame"},
    {"id": "streak_14", "name": "14-Day Streak", "description": "Two weeks unstoppable.", "icon": "flame"},
    {"id": "streak_30", "name": "30-Day Streak", "description": "A full month of dedication!", "icon": "crown"},
    {"id": "streak_100", "name": "100-Day Legend", "description": "100 days of steady progress!", "icon": "crown"},
    {"id": "quiz_master", "name": "Quiz Master", "description": "Solved 25+ MCQ practice questions.", "icon": "check"},
    {"id": "match_winner", "name": "Match Winner", "description": "Won a Friendly Match gold medal.", "icon": "trophy"},
    {"id": "solved_10", "name": "10 Solved", "description": "Solved 10 practice problems.", "icon": "star"},
    {"id": "solved_50", "name": "50 Solved", "description": "Solved 50 practice problems.", "icon": "star"},
    {"id": "solved_100", "name": "100 Solved", "description": "Joined the 100-problem club!", "icon": "award"},
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_local_date_key(dt: Optional[datetime], tz_offset: int) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt - timedelta(minutes=tz_offset)
    return local_dt.date().isoformat()


def _iso_week_key(date_key: str) -> str:
    d = date.fromisoformat(date_key)
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _parse_date(date_key: str) -> date:
    try:
        return date.fromisoformat(date_key)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date_key format; expected YYYY-MM-DD.")


def _get_or_create_settings(db: Session, student_id: int) -> SingaariSetting:
    row = db.query(SingaariSetting).filter(SingaariSetting.student_id == student_id).first()
    if not row:
        row = SingaariSetting(student_id=student_id)
        db.add(row)
        db.flush()
    return row


def _get_or_create_streak(db: Session, student_id: int) -> StreakRecord:
    row = db.query(StreakRecord).filter(StreakRecord.student_id == student_id).first()
    if not row:
        row = StreakRecord(student_id=student_id, freeze_used_dates=[])
        db.add(row)
        db.flush()
    return row


def _get_or_create_xp(db: Session, student_id: int) -> XpBadgeRecord:
    row = db.query(XpBadgeRecord).filter(XpBadgeRecord.student_id == student_id).first()
    if not row:
        row = XpBadgeRecord(student_id=student_id, badges=[])
        db.add(row)
        db.flush()
    return row


def _get_or_create_tour(db: Session, student_id: int) -> TourProgress:
    row = db.query(TourProgress).filter(TourProgress.student_id == student_id).first()
    if not row:
        row = TourProgress(student_id=student_id, completed_steps=[])
        db.add(row)
        db.flush()
    return row


def _get_or_create_chat_summary(db: Session, student_id: int) -> ChatSummary:
    row = db.query(ChatSummary).filter(ChatSummary.student_id == student_id).first()
    if not row:
        row = ChatSummary(student_id=student_id, summary_text="", recent_messages=[], preferences={})
        db.add(row)
        db.flush()
    return row


def _serialize_settings(s: SingaariSetting) -> SingaariSettingsOut:
    return SingaariSettingsOut(
        nickname=s.nickname,
        tanglish_enabled=bool(s.tanglish_enabled),
        nudge_frequency=s.nudge_frequency or "normal",
        chat_enabled=True if s.chat_enabled is None else bool(s.chat_enabled),
        sound_enabled=bool(s.sound_enabled),
        avatar_hidden=bool(s.avatar_hidden),
        browser_notifications=bool(s.browser_notifications),
        equipped_outfit=s.equipped_outfit or "classic_hoodie",
        equipped_accessory=s.equipped_accessory or "pencil_bun",
        snoozed_date=s.snoozed_date,
        tour_status=s.tour_status or "not_started",
        tour_step=s.tour_step or 0,
        welcome_seen=bool(s.welcome_seen),
        last_goal_prompt_date=s.last_goal_prompt_date,
        last_weekly_summary_week=s.last_weekly_summary_week,
        last_nudge_at=s.last_nudge_at.isoformat() if s.last_nudge_at else None,
    )


def _update_rolling_summary(chat_rec: ChatSummary, user_msg: str) -> None:
    """Lightweight deterministic preference extractor for multi-day memory."""
    low = (user_msg or "").lower()
    prefs = dict(chat_rec.preferences or {})
    notes = []
    if "prefer sql" in low or "like sql" in low or "sql in the morning" in low:
        prefs["subject_preference"] = "prefers SQL"
    if "prefer java" in low or "like java" in low or "java in the morning" in low:
        prefs["subject_preference"] = "prefers Java"
    if "morning" in low and ("study" in low or "practice" in low or "prefer" in low):
        prefs["time_preference"] = "likes studying in the morning"
    if "night" in low and ("study" in low or "practice" in low or "prefer" in low):
        prefs["time_preference"] = "likes studying in the evening/night"
    if "tired" in low or "stressed" in low or "hard day" in low:
        prefs["last_mood_note"] = "recently felt tired or stressed"
    chat_rec.preferences = prefs
    for v in prefs.values():
        notes.append(str(v))
    if notes:
        chat_rec.summary_text = "Student memory notes: " + "; ".join(notes[:4]) + "."


def _build_fallback_chat_reply(language: str) -> str:
    if language == "ta":
        return (
            "Ippo konjam yosikka kashtama irukku, aana naan inga dhaan irukken. "
            "Enna venum nu sollunga, right page-ku vazhi kaaturen."
        )
    return (
        "I'm having a little trouble thinking right now, but I'm still here. "
        "Tell me what you need and I'll point you to the right page."
    )


def _get_or_create_daily_progress(db: Session, student_id: int, date_key: str) -> DailyProgress:
    row = (
        db.query(DailyProgress)
        .filter(DailyProgress.student_id == student_id, DailyProgress.date_key == date_key)
        .first()
    )
    if not row:
        row = DailyProgress(student_id=student_id, date_key=date_key)
        db.add(row)
        db.flush()
    return row


def _unlock_badge(xp_rec: XpBadgeRecord, badge_id: str) -> Optional[SingaariBadgeOut]:
    existing = list(xp_rec.badges or [])
    if any(b.get("id") == badge_id for b in existing):
        return None
    meta = next((b for b in BADGE_CATALOG if b["id"] == badge_id), None)
    if not meta:
        return None
    unlocked_at = _utc_now().isoformat()
    entry = {**meta, "unlocked_at": unlocked_at}
    existing.append(entry)
    xp_rec.badges = existing
    return SingaariBadgeOut(**meta, unlocked=True, unlocked_at=unlocked_at)


def _sync_activity_and_compute_metrics(
    db: Session,
    student_id: int,
    date_key: str,
    tz_offset: int,
) -> Tuple[
    DailyProgress,
    SingaariSmartDefaultsOut,
    SingaariStreakOut,
    SingaariWeeklySummaryOut,
    List[SingaariRecommendationOut],
    int,
    int,
    int,
]:
    today = _parse_date(date_key)
    yesterday_key = (today - timedelta(days=1)).isoformat()
    week_start = today - timedelta(days=6)
    week_start_key = week_start.isoformat()
    curr_week_key = _iso_week_key(date_key)

    coding_rows = (
        db.query(CodingPracticeProgress, QuestionBankItem)
        .join(QuestionBankItem, CodingPracticeProgress.bank_item_id == QuestionBankItem.id)
        .filter(CodingPracticeProgress.student_id == student_id)
        .all()
    )
    obj_rows = (
        db.query(ObjectivePracticeProgress, QuestionBankItem)
        .join(QuestionBankItem, ObjectivePracticeProgress.bank_item_id == QuestionBankItem.id)
        .filter(ObjectivePracticeProgress.student_id == student_id)
        .all()
    )

    by_day_java: Dict[str, int] = defaultdict(int)
    by_day_sql: Dict[str, int] = defaultdict(int)
    by_day_mcq: Dict[str, int] = defaultdict(int)
    active_dates = set()

    total_java_solved = 0
    total_sql_solved = 0
    total_mcq_solved = 0
    total_mcq_attempts = 0
    total_mcq_correct = 0

    solved_bank_ids = set()
    mcq_topic_stats: Dict[str, Dict[str, int]] = defaultdict(lambda: {"attempts": 0, "correct": 0})

    for prog, item in coding_rows:
        q_type = (item.question_type or "").lower()
        is_sql = q_type == "sql"
        if prog.updated_at:
            d_upd = _to_local_date_key(prog.updated_at, tz_offset)
            if d_upd:
                active_dates.add(d_upd)
        if prog.status == "solved":
            solved_bank_ids.add(item.id)
            if is_sql:
                total_sql_solved += 1
            else:
                total_java_solved += 1
            d_sol = _to_local_date_key(prog.solved_at or prog.updated_at, tz_offset)
            if d_sol:
                active_dates.add(d_sol)
                if is_sql:
                    by_day_sql[d_sol] += 1
                else:
                    by_day_java[d_sol] += 1

    for prog, item in obj_rows:
        topic = item.topic or item.subject or "General"
        if prog.attempts_count and prog.attempts_count > 0:
            total_mcq_attempts += 1
            mcq_topic_stats[topic]["attempts"] += 1
            if prog.is_correct:
                total_mcq_correct += 1
                mcq_topic_stats[topic]["correct"] += 1
        if prog.updated_at and prog.attempts_count and prog.attempts_count > 0:
            d_upd = _to_local_date_key(prog.updated_at, tz_offset)
            if d_upd:
                active_dates.add(d_upd)
        if prog.is_correct or prog.status == "solved":
            solved_bank_ids.add(item.id)
            total_mcq_solved += 1
            d_sol = _to_local_date_key(prog.solved_at or prog.updated_at, tz_offset)
            if d_sol:
                active_dates.add(d_sol)
                by_day_mcq[d_sol] += 1

    # Sync today's DailyProgress with authoritative solved counts (monotonic max)
    prog_today = _get_or_create_daily_progress(db, student_id, date_key)
    prog_today.java_solved = max(prog_today.java_solved or 0, by_day_java.get(date_key, 0))
    prog_today.sql_solved = max(prog_today.sql_solved or 0, by_day_sql.get(date_key, 0))
    prog_today.mcq_solved = max(prog_today.mcq_solved or 0, by_day_mcq.get(date_key, 0))

    if (prog_today.java_solved + prog_today.sql_solved + prog_today.mcq_solved) > 0:
        active_dates.add(date_key)

    # Include any streak freeze dates
    streak_rec = _get_or_create_streak(db, student_id)
    freeze_dates = list(streak_rec.freeze_used_dates or [])
    for fd in freeze_dates:
        active_dates.add(fd)

    # Compute current & longest streaks ending today or yesterday
    current_streak = 0
    cursor = today if date_key in active_dates else (today - timedelta(days=1))
    if cursor.isoformat() in active_dates:
        while cursor.isoformat() in active_dates:
            current_streak += 1
            cursor -= timedelta(days=1)

    sorted_dates = sorted(active_dates)
    longest_streak = streak_rec.longest_streak or 0
    run = 0
    prev_d: Optional[date] = None
    for dk in sorted_dates:
        try:
            d = date.fromisoformat(dk)
        except ValueError:
            continue
        if prev_d and (d - prev_d).days == 1:
            run += 1
        else:
            run = 1
        if run > longest_streak:
            longest_streak = run
        prev_d = d

    streak_rec.current_streak = current_streak
    streak_rec.longest_streak = max(longest_streak, current_streak)
    if sorted_dates:
        streak_rec.last_active_date = sorted_dates[-1]

    freeze_available = streak_rec.freeze_week_key != curr_week_key
    missed_yesterday = (yesterday_key not in active_dates) and (
        bool(sorted_dates) and any(d < yesterday_key for d in sorted_dates)
    )

    streak_out = SingaariStreakOut(
        current_streak=streak_rec.current_streak,
        longest_streak=streak_rec.longest_streak,
        last_active_date=streak_rec.last_active_date,
        freeze_available=freeze_available,
        freeze_used_dates=freeze_dates[-10:],
        missed_yesterday=missed_yesterday,
        active_today=date_key in active_dates,
    )

    # 7-day rolling averages & weekly summary
    w_java = 0
    w_sql = 0
    w_mcq = 0
    best_day = None
    best_day_count = 0
    for offset in range(7):
        dk = (week_start + timedelta(days=offset)).isoformat()
        dj = by_day_java.get(dk, 0)
        ds = by_day_sql.get(dk, 0)
        dm = by_day_mcq.get(dk, 0)
        w_java += dj
        w_sql += ds
        w_mcq += dm
        day_total = dj + ds + dm
        if day_total > best_day_count:
            best_day_count = day_total
            best_day = dk

    avg_j = round(w_java / 7.0, 1)
    avg_s = round(w_sql / 7.0, 1)
    avg_m = round(w_mcq / 7.0, 1)

    smart_defaults = SingaariSmartDefaultsOut(
        java_suggested=max(1, min(10, int(round(avg_j + 0.6)) if avg_j > 0 else 2)),
        sql_suggested=max(1, min(10, int(round(avg_s + 0.6)) if avg_s > 0 else 2)),
        mcq_suggested=max(3, min(20, int(round(avg_m + 1)) if avg_m > 0 else 5)),
        avg_java_7d=avg_j,
        avg_sql_7d=avg_s,
        avg_mcq_7d=avg_m,
    )

    accuracy_pct = int(round((total_mcq_correct / total_mcq_attempts) * 100)) if total_mcq_attempts > 0 else 0

    weak_topic: Optional[str] = None
    weak_acc = 101.0
    for topic, st in mcq_topic_stats.items():
        if st["attempts"] >= 2:
            acc = (st["correct"] / st["attempts"]) * 100.0
            if acc < weak_acc:
                weak_acc = acc
                weak_topic = topic

    if weak_topic and weak_acc < 75:
        focus_area = f"Review {weak_topic} MCQs ({int(round(weak_acc))}% accuracy so far)."
    elif w_java < w_sql:
        focus_area = "Balance your week with a couple of Java practice problems."
    elif w_sql < w_java:
        focus_area = "Add a few SQL queries this week to keep query skills sharp."
    else:
        focus_area = "Great balance! Try a Medium challenge or Friendly Match."

    weekly_summary = SingaariWeeklySummaryOut(
        week_key=curr_week_key,
        start_date=week_start_key,
        end_date=date_key,
        total_solved=w_java + w_sql + w_mcq,
        java_solved=w_java,
        sql_solved=w_sql,
        mcq_solved=w_mcq,
        accuracy_pct=accuracy_pct,
        best_day=best_day,
        best_day_count=best_day_count,
        current_streak=streak_rec.current_streak,
        focus_area=focus_area,
    )

    # Smart recommendations
    recs: List[SingaariRecommendationOut] = []
    if weak_topic and weak_acc < 80:
        recs.append(
            SingaariRecommendationOut(
                kind="mcq",
                title=f"Brush up: {weak_topic}",
                subtitle=f"{int(round(weak_acc))}% accuracy — quick practice boosts confidence",
                to="/student/mcq-practice",
            )
        )

    next_java = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.is_practice.is_(True),
            QuestionBankItem.question_type == "coding",
        )
        .order_by(QuestionBankItem.practice_order.asc(), QuestionBankItem.id.asc())
        .all()
    )
    unsolved_java = next((q for q in next_java if q.id not in solved_bank_ids), None)
    if unsolved_java:
        title = (unsolved_java.payload or {}).get("title") or unsolved_java.topic or "Next Java Problem"
        recs.append(
            SingaariRecommendationOut(
                kind="java",
                title=title,
                subtitle=f"Java • {unsolved_java.topic or 'Practice'}",
                to=f"/student/practice/{unsolved_java.id}",
            )
        )

    next_sql = (
        db.query(QuestionBankItem)
        .filter(
            QuestionBankItem.is_practice.is_(True),
            QuestionBankItem.question_type == "sql",
        )
        .order_by(QuestionBankItem.practice_order.asc(), QuestionBankItem.id.asc())
        .all()
    )
    unsolved_sql = next((q for q in next_sql if q.id not in solved_bank_ids), None)
    if unsolved_sql:
        title = (unsolved_sql.payload or {}).get("title") or unsolved_sql.topic or "Next SQL Query"
        recs.append(
            SingaariRecommendationOut(
                kind="sql",
                title=title,
                subtitle=f"SQL • {unsolved_sql.topic or 'Practice'}",
                to=f"/student/sql-practice/{unsolved_sql.id}",
            )
        )

    recs.append(
        SingaariRecommendationOut(
            kind="roadmap",
            title="Follow your Roadmap",
            subtitle="See what topic comes next step by step",
            to="/student/roadmap",
        )
    )

    total_problems_solved = total_java_solved + total_sql_solved
    return (
        prog_today,
        smart_defaults,
        streak_out,
        weekly_summary,
        recs[:4],
        total_problems_solved,
        total_mcq_solved,
        total_sql_solved,
    )


def _compute_completion(goal: Optional[UserGoal], prog: DailyProgress) -> Tuple[bool, int]:
    j_t = goal.java_target if goal else 2
    s_t = goal.sql_target if goal else 2
    m_t = goal.mcq_target if goal else 0
    total_target = j_t + s_t + m_t
    if total_target <= 0:
        return False, 0
    done = (
        min(prog.java_solved or 0, j_t)
        + min(prog.sql_solved or 0, s_t)
        + min(prog.mcq_solved or 0, m_t)
    )
    pct = min(100, int(round((done / total_target) * 100)))
    is_done = (
        (prog.java_solved or 0) >= j_t
        and (prog.sql_solved or 0) >= s_t
        and (prog.mcq_solved or 0) >= m_t
    )
    return is_done, pct


def _build_badges_out(xp_rec: XpBadgeRecord) -> List[SingaariBadgeOut]:
    unlocked_map = {b["id"]: b.get("unlocked_at") for b in (xp_rec.badges or []) if isinstance(b, dict) and b.get("id")}
    return [
        SingaariBadgeOut(
            id=b["id"],
            name=b["name"],
            description=b["description"],
            icon=b["icon"],
            unlocked=b["id"] in unlocked_map,
            unlocked_at=unlocked_map.get(b["id"]),
        )
        for b in BADGE_CATALOG
    ]


def _sync_passive_badges(
    db: Session,
    student_id: int,
    xp_rec: XpBadgeRecord,
    streak_out: SingaariStreakOut,
    total_problems_solved: int,
    total_mcq_solved: int,
    settings: SingaariSetting,
) -> List[SingaariBadgeOut]:
    newly: List[SingaariBadgeOut] = []
    if settings.tour_status == "completed":
        b = _unlock_badge(xp_rec, "tour_completed")
        if b:
            newly.append(b)
    if xp_rec.total_java_runs > 0:
        b = _unlock_badge(xp_rec, "first_run")
        if b:
            newly.append(b)
    if xp_rec.total_sql_runs > 0:
        b = _unlock_badge(xp_rec, "sql_starter")
        if b:
            newly.append(b)
    for thresh, bid in [(3, "streak_3"), (7, "streak_7"), (14, "streak_14"), (30, "streak_30"), (100, "streak_100")]:
        if streak_out.longest_streak >= thresh:
            b = _unlock_badge(xp_rec, bid)
            if b:
                newly.append(b)
    if total_mcq_solved >= 25:
        b = _unlock_badge(xp_rec, "quiz_master")
        if b:
            newly.append(b)
    won_match = (
        db.query(FriendlyMatchParticipant.id)
        .filter(FriendlyMatchParticipant.student_id == student_id, FriendlyMatchParticipant.medal == "gold")
        .first()
    )
    if won_match:
        b = _unlock_badge(xp_rec, "match_winner")
        if b:
            newly.append(b)
    for thresh, bid in [(10, "solved_10"), (50, "solved_50"), (100, "solved_100")]:
        if total_problems_solved >= thresh:
            b = _unlock_badge(xp_rec, bid)
            if b:
                newly.append(b)
    return newly


def _build_state_response(
    db: Session,
    student: User,
    date_key: str,
    tz_offset: int,
) -> Tuple[SingaariStateResponse, List[SingaariBadgeOut]]:
    _parse_date(date_key)
    settings = _get_or_create_settings(db, student.id)
    xp_rec = _get_or_create_xp(db, student.id)
    goal_row = (
        db.query(UserGoal)
        .filter(UserGoal.student_id == student.id, UserGoal.date_key == date_key)
        .first()
    )
    (
        prog_today,
        smart_defaults,
        streak_out,
        weekly_summary,
        recs,
        total_problems_solved,
        total_mcq_solved,
        _total_sql_solved,
    ) = _sync_activity_and_compute_metrics(db, student.id, date_key, tz_offset)

    newly_unlocked = _sync_passive_badges(
        db, student.id, xp_rec, streak_out, total_problems_solved, total_mcq_solved, settings
    )

    is_done, pct = _compute_completion(goal_row, prog_today)
    goal_out = (
        SingaariGoalOut(
            date_key=date_key,
            java_target=goal_row.java_target,
            sql_target=goal_row.sql_target,
            mcq_target=goal_row.mcq_target,
            study_minutes_target=goal_row.study_minutes_target,
            edit_count=goal_row.edit_count or 0,
            can_edit=(goal_row.edit_count or 0) < 1,
            mood=goal_row.mood,
            is_set=True,
        )
        if goal_row
        else SingaariGoalOut(
            date_key=date_key,
            java_target=smart_defaults.java_suggested,
            sql_target=smart_defaults.sql_suggested,
            mcq_target=0,
            study_minutes_target=0,
            edit_count=0,
            can_edit=True,
            mood=None,
            is_set=False,
        )
    )

    prog_out = SingaariProgressOut(
        date_key=date_key,
        java_solved=prog_today.java_solved or 0,
        sql_solved=prog_today.sql_solved or 0,
        mcq_solved=prog_today.mcq_solved or 0,
        study_minutes=prog_today.study_minutes or 0,
        java_attempts=prog_today.java_attempts or 0,
        sql_attempts=prog_today.sql_attempts or 0,
        mcq_attempts=prog_today.mcq_attempts or 0,
        mcq_correct=prog_today.mcq_correct or 0,
        errors_count=prog_today.errors_count or 0,
        matches_won=prog_today.matches_won or 0,
        matches_lost=prog_today.matches_lost or 0,
        goal_completed_celebrated=bool(prog_today.goal_completed_celebrated),
        is_goal_complete=is_done,
        completion_pct=pct,
    )

    total_xp = xp_rec.total_xp or 0
    level = 1 + (total_xp // XP_PER_LEVEL)
    xp_rec.level = level
    xp_out = SingaariXpOut(
        total_xp=total_xp,
        level=level,
        xp_in_level=total_xp % XP_PER_LEVEL,
        xp_for_next_level=XP_PER_LEVEL,
        total_problems_solved=total_problems_solved,
        badges=_build_badges_out(xp_rec),
    )

    settings_out = _serialize_settings(settings)

    db.commit()
    return (
        SingaariStateResponse(
            goal=goal_out,
            progress=prog_out,
            streak=streak_out,
            xp=xp_out,
            settings=settings_out,
            smart_defaults=smart_defaults,
            recommendations=recs,
            weekly_summary=weekly_summary,
        ),
        newly_unlocked,
    )


@router.get("/state", response_model=SingaariStateResponse)
def get_singaari_state(
    date_key: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    tz_offset: int = Query(0, ge=-840, le=840),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    state, _ = _build_state_response(db, current_student, date_key, tz_offset)
    return state


@router.put("/goals", response_model=SingaariStateResponse)
def set_daily_goal(
    payload: SingaariGoalUpdateRequest,
    tz_offset: int = Query(0, ge=-840, le=840),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    _parse_date(payload.date_key)
    row = (
        db.query(UserGoal)
        .filter(UserGoal.student_id == current_student.id, UserGoal.date_key == payload.date_key)
        .first()
    )
    if row:
        if (row.edit_count or 0) >= 1:
            raise HTTPException(
                status_code=400,
                detail="Today's goal can only be edited once after setting it.",
            )
        row.java_target = payload.java_target
        row.sql_target = payload.sql_target
        row.mcq_target = payload.mcq_target
        row.study_minutes_target = payload.study_minutes_target
        row.edit_count = (row.edit_count or 0) + 1
    else:
        row = UserGoal(
            student_id=current_student.id,
            date_key=payload.date_key,
            java_target=payload.java_target,
            sql_target=payload.sql_target,
            mcq_target=payload.mcq_target,
            study_minutes_target=payload.study_minutes_target,
            edit_count=0,
        )
        db.add(row)

    settings = _get_or_create_settings(db, current_student.id)
    settings.last_goal_prompt_date = payload.date_key
    db.flush()
    state, _ = _build_state_response(db, current_student, payload.date_key, tz_offset)
    return state


@router.post("/goals/reset", response_model=SingaariStateResponse)
def reset_daily_goal(
    payload: SingaariResetGoalRequest,
    tz_offset: int = Query(0, ge=-840, le=840),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    row = (
        db.query(UserGoal)
        .filter(UserGoal.student_id == current_student.id, UserGoal.date_key == payload.date_key)
        .first()
    )
    if row:
        db.delete(row)
    settings = _get_or_create_settings(db, current_student.id)
    settings.last_goal_prompt_date = None
    db.flush()
    state, _ = _build_state_response(db, current_student, payload.date_key, tz_offset)
    return state


@router.post("/mood", response_model=SingaariStateResponse)
def set_daily_mood(
    payload: SingaariMoodRequest,
    tz_offset: int = Query(0, ge=-840, le=840),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    row = (
        db.query(UserGoal)
        .filter(UserGoal.student_id == current_student.id, UserGoal.date_key == payload.date_key)
        .first()
    )
    if not row:
        row = UserGoal(
            student_id=current_student.id,
            date_key=payload.date_key,
            java_target=2,
            sql_target=2,
            mcq_target=0,
            study_minutes_target=0,
            edit_count=0,
            mood=payload.mood,
        )
        db.add(row)
    else:
        row.mood = payload.mood
    db.add(MoodLog(student_id=current_student.id, date_key=payload.date_key, mood=payload.mood))
    db.flush()
    state, _ = _build_state_response(db, current_student, payload.date_key, tz_offset)
    return state


@router.patch("/settings", response_model=SingaariSettingsOut)
def update_singaari_settings(
    payload: SingaariSettingsPatchRequest,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    s = _get_or_create_settings(db, current_student.id)
    data = payload.model_dump(exclude_unset=True)
    touch_nudge = data.pop("touch_nudge", False)
    if "nickname" in data and data["nickname"] is not None:
        data["nickname"] = sanitize_singaari_text(data["nickname"], max_length=60) or None
    for k, v in data.items():
        setattr(s, k, v)
    if touch_nudge:
        s.last_nudge_at = _utc_now()
    if "tour_status" in data or "tour_step" in data:
        tp = _get_or_create_tour(db, current_student.id)
        tp.status = s.tour_status
        tp.current_step = s.tour_step or 0
        if s.tour_status == "completed":
            tp.completed_at = _utc_now()
    if s.tour_status == "completed":
        xp_rec = _get_or_create_xp(db, current_student.id)
        _unlock_badge(xp_rec, "tour_completed")
    db.commit()
    db.refresh(s)
    return _serialize_settings(s)


@router.post("/streak-freeze", response_model=SingaariStateResponse)
def use_streak_freeze(
    payload: SingaariFreezeRequest,
    tz_offset: int = Query(0, ge=-840, le=840),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    today = _parse_date(payload.date_key)
    curr_week_key = _iso_week_key(payload.date_key)
    streak_rec = _get_or_create_streak(db, current_student.id)
    if streak_rec.freeze_week_key == curr_week_key:
        raise HTTPException(status_code=400, detail="Weekly streak freeze already used this week.")
    yesterday_key = (today - timedelta(days=1)).isoformat()
    used = list(streak_rec.freeze_used_dates or [])
    if yesterday_key not in used:
        used.append(yesterday_key)
    streak_rec.freeze_used_dates = used
    streak_rec.freeze_week_key = curr_week_key
    db.flush()
    state, _ = _build_state_response(db, current_student, payload.date_key, tz_offset)
    return state


@router.post("/event", response_model=SingaariEventResponse)
def record_singaari_event(
    payload: SingaariEventRequest,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    prog = _get_or_create_daily_progress(db, current_student.id, payload.date_key)
    xp_rec = _get_or_create_xp(db, current_student.id)
    settings = _get_or_create_settings(db, current_student.id)
    goal_row = (
        db.query(UserGoal)
        .filter(UserGoal.student_id == current_student.id, UserGoal.date_key == payload.date_key)
        .first()
    )

    was_complete, _ = _compute_completion(goal_row, prog)
    xp_awarded = 0
    newly_unlocked: List[SingaariBadgeOut] = []

    et = payload.event_type
    if et == "java_run_error":
        prog.java_attempts = (prog.java_attempts or 0) + 1
        prog.errors_count = (prog.errors_count or 0) + 1
        xp_rec.total_java_runs = (xp_rec.total_java_runs or 0) + 1
        b = _unlock_badge(xp_rec, "first_run")
        if b:
            newly_unlocked.append(b)
    elif et == "sql_run_error":
        prog.sql_attempts = (prog.sql_attempts or 0) + 1
        prog.errors_count = (prog.errors_count or 0) + 1
        xp_rec.total_sql_runs = (xp_rec.total_sql_runs or 0) + 1
        b = _unlock_badge(xp_rec, "sql_starter")
        if b:
            newly_unlocked.append(b)
    elif et == "java_run_ok":
        prog.java_attempts = (prog.java_attempts or 0) + 1
        xp_rec.total_java_runs = (xp_rec.total_java_runs or 0) + 1
        b = _unlock_badge(xp_rec, "first_run")
        if b:
            newly_unlocked.append(b)
    elif et == "sql_run_ok":
        prog.sql_attempts = (prog.sql_attempts or 0) + 1
        xp_rec.total_sql_runs = (xp_rec.total_sql_runs or 0) + 1
        b = _unlock_badge(xp_rec, "sql_starter")
        if b:
            newly_unlocked.append(b)
    elif et == "tests_failed":
        prog.errors_count = (prog.errors_count or 0) + 1
    elif et == "java_solved":
        prog.java_solved = (prog.java_solved or 0) + 1
        prog.java_attempts = (prog.java_attempts or 0) + 1
        xp_rec.total_java_runs = (xp_rec.total_java_runs or 0) + 1
        xp_awarded = 35 if payload.attempts_count == 1 else 25
        xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
        b = _unlock_badge(xp_rec, "first_run")
        if b:
            newly_unlocked.append(b)
    elif et == "sql_solved":
        prog.sql_solved = (prog.sql_solved or 0) + 1
        prog.sql_attempts = (prog.sql_attempts or 0) + 1
        xp_rec.total_sql_runs = (xp_rec.total_sql_runs or 0) + 1
        xp_awarded = 35 if payload.attempts_count == 1 else 25
        xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
        b = _unlock_badge(xp_rec, "sql_starter")
        if b:
            newly_unlocked.append(b)
    elif et == "mcq_completed":
        prog.mcq_attempts = (prog.mcq_attempts or 0) + 1
        if payload.is_correct:
            prog.mcq_correct = (prog.mcq_correct or 0) + 1
            prog.mcq_solved = (prog.mcq_solved or 0) + 1
            xp_awarded = 10
            xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
    elif et == "match_win":
        prog.matches_won = (prog.matches_won or 0) + 1
        xp_awarded = 50
        xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
        b = _unlock_badge(xp_rec, "match_winner")
        if b:
            newly_unlocked.append(b)
    elif et == "match_loss":
        prog.matches_lost = (prog.matches_lost or 0) + 1
        xp_awarded = 10
        xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
    elif et == "tour_completed":
        settings.tour_status = "completed"
        xp_awarded = 25
        xp_rec.total_xp = (xp_rec.total_xp or 0) + xp_awarded
        b = _unlock_badge(xp_rec, "tour_completed")
        if b:
            newly_unlocked.append(b)
    elif et == "study_minute_tick":
        prog.study_minutes = (prog.study_minutes or 0) + 1
    elif et == "goal_celebrated":
        prog.goal_completed_celebrated = True

    db.flush()
    state, passive_new = _build_state_response(db, current_student, payload.date_key, payload.tz_offset)
    newly_unlocked.extend(passive_new)

    is_complete_now = state.progress.is_goal_complete
    goal_just_completed = bool(is_complete_now and not was_complete and not state.progress.goal_completed_celebrated)
    if goal_just_completed:
        xp_rec.total_xp = (xp_rec.total_xp or 0) + 40
        xp_awarded += 40
        prog.goal_completed_celebrated = True
        total_xp = xp_rec.total_xp
        xp_rec.level = 1 + (total_xp // XP_PER_LEVEL)
        state.xp.total_xp = total_xp
        state.xp.level = xp_rec.level
        state.xp.xp_in_level = total_xp % XP_PER_LEVEL
        state.progress.goal_completed_celebrated = True
        db.commit()

    return SingaariEventResponse(
        xp_awarded=xp_awarded,
        newly_unlocked_badges=newly_unlocked,
        goal_just_completed=goal_just_completed,
        state=state,
    )


@router.get("/chat/history", response_model=SingaariChatHistoryResponse)
def get_chat_history(
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    chat_rec = _get_or_create_chat_summary(db, current_student.id)
    msgs = [
        SingaariChatMessage(
            role=m.get("role", "user"),
            content=sanitize_singaari_text(m.get("content", "")),
            created_at=m.get("created_at"),
        )
        for m in (chat_rec.recent_messages or [])[-12:]
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ]
    return SingaariChatHistoryResponse(
        summary_text=chat_rec.summary_text or "",
        messages=msgs,
    )


@router.delete("/chat/history")
def clear_chat_history(
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    chat_rec = _get_or_create_chat_summary(db, current_student.id)
    chat_rec.recent_messages = []
    chat_rec.summary_text = ""
    chat_rec.preferences = {}
    db.commit()
    return {"cleared": True}


@router.post("/chat")
async def singaari_chat(
    payload: SingaariChatRequest,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    settings = _get_or_create_settings(db, current_student.id)
    if settings.chat_enabled is False:
        raise HTTPException(status_code=403, detail="Chat is turned off in Singaari settings.")

    clean_user_msg = sanitize_singaari_text(payload.message, max_length=1500)
    if not clean_user_msg:
        raise HTTPException(status_code=400, detail="Please type a short message first.")

    gateway = get_llm_gateway()
    try:
        gateway.check_rate_limit(current_student.id)
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))

    chat_rec = _get_or_create_chat_summary(db, current_student.id)
    _update_rolling_summary(chat_rec, clean_user_msg)

    # Build context object strictly without sensitive data
    ctx = payload.context.model_dump() if payload.context else {}
    if not ctx.get("first_name"):
        ctx["first_name"] = settings.nickname or (current_student.name or "").split(" ")[0]

    system_prompt = build_singaari_system_prompt(
        language=payload.language,
        context=ctx,
        memory_summary=chat_rec.summary_text or "",
    )
    if payload.explain_level == "simple":
        system_prompt += "\n\nEXPLANATION LEVEL\n- Explain in very simple beginner words using one tiny everyday analogy."
    elif payload.explain_level == "interview":
        system_prompt += "\n\nEXPLANATION LEVEL\n- Explain concisely in interview-style, mentioning complexity or edge cases."

    # Use last 10-12 turns
    history_source = payload.history if payload.history is not None else [
        SingaariChatMessage(role=m["role"], content=m["content"])
        for m in (chat_rec.recent_messages or [])[-10:]
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ]
    llm_messages = [LLMMessage(role="system", content=system_prompt)]
    for h in history_source[-10:]:
        llm_messages.append(LLMMessage(role=h.role, content=sanitize_singaari_text(h.content, max_length=1500)))
    llm_messages.append(LLMMessage(role="user", content=clean_user_msg))

    llm_req = LLMRequest(messages=llm_messages, max_tokens=520, temperature=0.55, timeout_seconds=15.0)

    def _persist_turn(assistant_text: str) -> None:
        now_iso = _utc_now().isoformat()
        recent = list(chat_rec.recent_messages or [])
        recent.append({"role": "user", "content": clean_user_msg, "created_at": now_iso})
        recent.append({"role": "assistant", "content": assistant_text, "created_at": now_iso})
        chat_rec.recent_messages = recent[-12:]
        db.commit()

    # Check FAQ cache (only when no code snippet or active problem context is attached)
    can_cache = (
        not ctx.get("attached_code")
        and not ctx.get("problem_statement")
        and not ctx.get("problem_title")
        and not payload.explain_level
        and len(history_source) <= 1
    )
    if can_cache:
        cached = gateway.get_cached_faq(payload.language, clean_user_msg)
        if cached:
            safe_text = sanitize_singaari_text(cached.text)
            _persist_turn(safe_text)
            if payload.stream:
                async def _cached_sse():
                    yield f"data: {json.dumps({'token': safe_text})}\n\n"
                    yield f"data: {json.dumps({'done': True, 'text': safe_text, 'fallback': False, 'cached': True})}\n\n"
                return StreamingResponse(_cached_sse(), media_type="text/event-stream")
            return {"text": safe_text, "fallback": False, "cached": True}

    if not payload.stream:
        try:
            resp = await gateway.complete(llm_req)
            parsed_emotion, stripped_text = extract_emotion_tag(resp.text)
            safe_text = sanitize_singaari_text(stripped_text) or _build_fallback_chat_reply(payload.language)
            if can_cache:
                gateway.store_cached_faq(payload.language, clean_user_msg, resp)
            _persist_turn(safe_text)
            return {
                "text": safe_text,
                "emotion": parsed_emotion,
                "fallback": False,
                "provider": resp.provider,
            }
        except (AllKeysExhaustedError, LLMProviderError):
            fallback = sanitize_singaari_text(_build_fallback_chat_reply(payload.language))
            _persist_turn(fallback)
            return {"text": fallback, "emotion": "apologetic", "fallback": True}

    # SSE streaming response with instant fallback if all keys fail
    async def _event_stream():
        collected = []
        used_fallback = False
        header_buf = ""
        header_parsed = False
        parsed_emotion = None
        try:
            async for chunk in gateway.stream(llm_req):
                if not header_parsed:
                    header_buf += chunk
                    if len(header_buf) < 40 and "[" in header_buf and "]" not in header_buf:
                        continue
                    header_parsed = True
                    parsed_emotion, remaining = extract_emotion_tag(header_buf)
                    if parsed_emotion:
                        yield f"data: {json.dumps({'emotion': parsed_emotion})}\n\n"
                    chunk = remaining
                    if not chunk:
                        continue
                safe_chunk = sanitize_singaari_text(chunk, max_length=2000)
                # Preserve single leading/trailing spaces between tokens when stripping emojis
                if chunk and chunk.startswith(" ") and safe_chunk and not safe_chunk.startswith(" "):
                    safe_chunk = " " + safe_chunk
                if chunk and chunk.endswith(" ") and safe_chunk and not safe_chunk.endswith(" "):
                    safe_chunk = safe_chunk + " "
                if safe_chunk:
                    collected.append(safe_chunk)
                    yield f"data: {json.dumps({'token': safe_chunk})}\n\n"
            if not header_parsed and header_buf:
                parsed_emotion, remaining = extract_emotion_tag(header_buf)
                if parsed_emotion:
                    yield f"data: {json.dumps({'emotion': parsed_emotion})}\n\n"
                safe_rem = sanitize_singaari_text(remaining, max_length=2000)
                if safe_rem:
                    collected.append(safe_rem)
                    yield f"data: {json.dumps({'token': safe_rem})}\n\n"
        except (AllKeysExhaustedError, LLMProviderError):
            used_fallback = True
            parsed_emotion = "apologetic"
            fallback_text = sanitize_singaari_text(_build_fallback_chat_reply(payload.language))
            collected = [fallback_text]
            yield f"data: {json.dumps({'emotion': 'apologetic'})}\n\n"
            yield f"data: {json.dumps({'token': fallback_text})}\n\n"

        final_text = sanitize_singaari_text("".join(collected)) or _build_fallback_chat_reply(payload.language)
        if not used_fallback and can_cache:
            from app.services.llm_gateway.base import LLMResponse
            gateway.store_cached_faq(
                payload.language,
                clean_user_msg,
                LLMResponse(text=final_text, provider="cache", model="", key_slot=0, latency_ms=0),
            )
        _persist_turn(final_text)
        yield f"data: {json.dumps({'done': True, 'text': final_text, 'emotion': parsed_emotion, 'fallback': used_fallback})}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/weekly-summary/message", response_model=SingaariWeeklyMessageResponse)
async def get_weekly_summary_message(
    date_key: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    tz_offset: int = Query(0, ge=-840, le=840),
    language: str = Query("en"),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    state, _ = _build_state_response(db, current_student, date_key, tz_offset)
    ws = state.weekly_summary
    lang = "ta" if language in ("ta", "tanglish") else "en"
    template_msg = (
        f"Indha week {ws.total_solved} problems solve pannirukeenga, "
        f"MCQ accuracy {ws.accuracy_pct}%, streak {ws.current_streak} days. "
        f"Next week focus: {ws.focus_area}"
        if lang == "ta"
        else (
            f"This week you solved {ws.total_solved} problems with {ws.accuracy_pct}% MCQ accuracy "
            f"and a {ws.current_streak}-day streak. Next focus: {ws.focus_area}"
        )
    )
    gateway = get_llm_gateway()
    sys_prompt = build_singaari_system_prompt(
        language=lang,
        context={
            "first_name": state.settings.nickname or (current_student.name or "").split(" ")[0],
            "current_page": "Weekly Summary",
            "streak_days": ws.current_streak,
        },
    )
    user_prompt = (
        f"Write a warm 2-sentence Sunday weekly wrap-up with NO emojis: "
        f"total solved={ws.total_solved} (Java={ws.java_solved}, SQL={ws.sql_solved}, MCQ={ws.mcq_solved}), "
        f"MCQ accuracy={ws.accuracy_pct}%, best day={ws.best_day or 'none'} ({ws.best_day_count}), "
        f"streak={ws.current_streak} days, suggested focus='{ws.focus_area}'."
    )
    try:
        resp = await gateway.complete(
            LLMRequest(
                messages=[
                    LLMMessage(role="system", content=sys_prompt),
                    LLMMessage(role="user", content=user_prompt),
                ],
                max_tokens=160,
                temperature=0.6,
                timeout_seconds=8.0,
            )
        )
        safe = sanitize_singaari_text(resp.text)
        if safe:
            return SingaariWeeklyMessageResponse(message=safe, source="llm")
    except (AllKeysExhaustedError, LLMProviderError):
        pass
    return SingaariWeeklyMessageResponse(message=sanitize_singaari_text(template_msg), source="template")


@admin_router.get("/llm-status")
def get_llm_key_health(
    _admin: User = Depends(require_admin),
):
    """Protected admin endpoint showing masked key health (last 4 chars only)."""
    return get_llm_gateway().status_report()
