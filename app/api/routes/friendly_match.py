import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import random
import string
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
import jwt
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_student
from app.api.routes.student import _extract_practice_meta
from app.core.security import decode_access_token
from app.db.session import SessionLocal, get_db
from app.models.entities import (
    CodingPracticeProgress,
    FriendlyMatch,
    FriendlyMatchMessage,
    FriendlyMatchParticipant,
    QuestionBankItem,
    User,
)
from app.schemas.friendly_match import (
    FriendlyMatchCommsStateOut,
    FriendlyMatchCreateRequest,
    FriendlyMatchDetailOut,
    FriendlyMatchHistoryEntryOut,
    FriendlyMatchHistoryResponse,
    FriendlyMatchInviteCardOut,
    FriendlyMatchInviteRequest,
    FriendlyMatchJoinByCodeRequest,
    FriendlyMatchLeaderboardEntryOut,
    FriendlyMatchMessageCreateRequest,
    FriendlyMatchMessageOut,
    FriendlyMatchMetaOut,
    FriendlyMatchMetaTopicOut,
    FriendlyMatchParticipantOut,
    FriendlyMatchPresenceOut,
    FriendlyMatchQuestionOut,
    FriendlyMatchQuestionPoolItemOut,
    FriendlyMatchRespondRequest,
    FriendlyMatchSubmitRequest,
    FriendlyMatchSummaryOut,
    FriendlyMatchTypingRequest,
    FriendlyMatchTypingUserOut,
    FriendlyMatchVoiceStateOut,
    OnlineStudentOut,
)
from app.services.grading import build_student_question_view

router = APIRouter(prefix="/student/friendly-matches", tags=["Friendly Matches"])

ONLINE_WINDOW_SECONDS = 55
MEDAL_BY_RANK = {1: "gold", 2: "silver", 3: "bronze"}
TYPING_TTL_SECONDS = 4


class _MatchCommsManager:
    """In-memory WebSocket coordinator for live chat, typing status, solve alerts, and WebRTC signaling."""

    def __init__(self) -> None:
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.connections: Dict[int, Dict[int, WebSocket]] = defaultdict(dict)
        # typing_states[match_id][(student_id, scope)] = { student_id, name, scope, updated_at, expires_at }
        self.typing_states: Dict[int, Dict[Tuple[int, str], Dict[str, Any]]] = defaultdict(dict)
        # voice_states[match_id][student_id] = { student_id, name, in_voice, muted, speaking }
        self.voice_states: Dict[int, Dict[int, Dict[str, Any]]] = defaultdict(dict)

    def register_ws(self, match_id: int, student_id: int, ws: WebSocket) -> None:
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        self.connections[match_id][student_id] = ws

    def unregister_ws(self, match_id: int, student_id: int, ws: Optional[WebSocket] = None) -> bool:
        room = self.connections.get(match_id)
        if room and (ws is None or room.get(student_id) is ws):
            room.pop(student_id, None)
            if not room:
                self.connections.pop(match_id, None)
        # Clear active typing/voice cleanly on disconnect
        t_room = self.typing_states.get(match_id)
        if t_room:
            for k in [key for key in list(t_room.keys()) if key[0] == student_id]:
                t_room.pop(k, None)
        v_room = self.voice_states.get(match_id)
        had_voice = False
        if v_room and student_id in v_room:
            had_voice = bool(v_room[student_id].get("in_voice"))
            v_room.pop(student_id, None)
        return had_voice

    def set_typing(self, match_id: int, student_id: int, name: str, scope: str, is_typing: bool) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        t_room = self.typing_states[match_id]
        key = (student_id, scope)
        if is_typing:
            t_room[key] = {
                "student_id": student_id,
                "name": name,
                "scope": scope,
                "updated_at": now.isoformat(),
                "expires_at": now + timedelta(seconds=TYPING_TTL_SECONDS),
            }
        else:
            t_room.pop(key, None)
        return self.get_typing_users(match_id, now=now)

    def clear_all_typing_for_user(self, match_id: int, student_id: int) -> None:
        t_room = self.typing_states.get(match_id)
        if t_room:
            for k in [key for key in list(t_room.keys()) if key[0] == student_id]:
                t_room.pop(k, None)

    def get_typing_users(self, match_id: int, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        ref = now or datetime.now(timezone.utc)
        t_room = self.typing_states.get(match_id)
        if not t_room:
            return []
        active: List[Dict[str, Any]] = []
        expired_keys: List[Tuple[int, str]] = []
        for key, item in t_room.items():
            if item["expires_at"] <= ref:
                expired_keys.append(key)
            else:
                active.append(
                    {
                        "student_id": item["student_id"],
                        "name": item["name"],
                        "scope": item["scope"],
                        "updated_at": item["updated_at"],
                    }
                )
        for k in expired_keys:
            t_room.pop(k, None)
        return active

    def set_voice_state(
        self,
        match_id: int,
        student_id: int,
        name: str,
        in_voice: bool,
        muted: bool = True,
        speaking: bool = False,
    ) -> List[Dict[str, Any]]:
        v_room = self.voice_states[match_id]
        if not in_voice:
            v_room.pop(student_id, None)
        else:
            v_room[student_id] = {
                "student_id": student_id,
                "name": name,
                "in_voice": True,
                "muted": bool(muted),
                "speaking": bool(speaking and not muted),
            }
        return self.get_voice_states(match_id)

    def get_voice_states(self, match_id: int) -> List[Dict[str, Any]]:
        v_room = self.voice_states.get(match_id)
        if not v_room:
            return []
        return list(v_room.values())

    async def broadcast(self, match_id: int, event: Dict[str, Any], exclude_student_id: Optional[int] = None) -> None:
        room = dict(self.connections.get(match_id) or {})
        dead: List[int] = []
        for sid, ws in room.items():
            if exclude_student_id is not None and sid == exclude_student_id:
                continue
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(sid)
        for sid in dead:
            self.unregister_ws(match_id, sid, room.get(sid))

    async def send_to_player(self, match_id: int, target_student_id: int, event: Dict[str, Any]) -> None:
        room = self.connections.get(match_id)
        if not room:
            return
        ws = room.get(target_student_id)
        if not ws:
            return
        try:
            await ws.send_json(event)
        except Exception:
            self.unregister_ws(match_id, target_student_id, ws)

    def broadcast_from_sync(self, match_id: int, event: Dict[str, Any]) -> None:
        if not self.loop or self.loop.is_closed() or match_id not in self.connections:
            return
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(match_id, event), self.loop)
        except RuntimeError:
            pass


_match_hub = _MatchCommsManager()


def _serialize_message(msg: FriendlyMatchMessage) -> Dict[str, Any]:
    return {
        "id": msg.id,
        "match_id": msg.match_id,
        "student_id": msg.student_id,
        "sender_name": msg.sender_name,
        "message_type": msg.message_type,
        "content": msg.content,
        "meta": dict(msg.meta or {}),
        "created_at": (_ensure_utc(msg.created_at) or datetime.now(timezone.utc)).isoformat(),
    }


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_online(last_seen_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    seen = _ensure_utc(last_seen_at)
    if not seen:
        return False
    ref = now or datetime.now(timezone.utc)
    return (ref - seen).total_seconds() <= ONLINE_WINDOW_SECONDS


def _tier_from_points(points: int, total_matches: int) -> str:
    if total_matches == 0:
        return "Unranked"
    if points >= 1500:
        return "Grandmaster"
    if points >= 900:
        return "Diamond"
    if points >= 450:
        return "Gold"
    if points >= 200:
        return "Silver"
    if points >= 50:
        return "Bronze"
    return "Challenger"


def _medal_for_rank(rank: int, total_contestants: int = 4) -> str:
    """Assign trophy medal dynamically for 2, 3, or 4 player friendly matches.

    - 2 players: 1st = gold, 2nd (last) = lost
    - 3 players: 1st = gold, 2nd = silver, 3rd (last) = lost
    - 4 players: 1st = gold, 2nd = silver, 3rd = bronze, 4th (last) = lost
    """
    n = max(2, int(total_contestants or 2))
    if rank >= n:
        return "lost"
    return MEDAL_BY_RANK.get(rank, "lost")


def _generate_match_code(db: Session) -> str:
    alphabet = string.ascii_uppercase + string.digits
    for _ in range(25):
        code = "FM-" + "".join(random.choices(alphabet, k=4))
        exists = db.query(FriendlyMatch.id).filter(FriendlyMatch.match_code == code).first()
        if not exists:
            return code
    return f"FM-{random.randint(10000, 99999)}"


def _sync_match_state(db: Session, match: FriendlyMatch, now: Optional[datetime] = None) -> bool:
    """Finalize expired or completed in-progress friendly matches and assign Gold/Silver/Bronze/Lost medals."""
    if match.status != "in_progress":
        return False

    ref_now = now or datetime.now(timezone.utc)
    changed = False

    started = _ensure_utc(match.started_at) or _ensure_utc(match.created_at) or ref_now
    expires_at = started + timedelta(minutes=max(1, int(match.duration_minutes or 20)))
    timed_out = ref_now >= expires_at

    joined_parts = [p for p in match.participants if p.invite_status == "joined"]
    total_contestants = max(
        2, sum(1 for p in match.participants if p.invite_status in ("joined", "left"))
    )
    win_slots = max(1, total_contestants - 1)
    total_q = len(match.question_ids or [])

    # Sort already-finished participants chronologically to ensure deterministic 1..N ranks
    finishers = [p for p in joined_parts if p.all_solved_at is not None]
    finishers.sort(
        key=lambda p: (
            _ensure_utc(p.all_solved_at) or ref_now,
            int(p.elapsed_seconds or 0),
            p.id,
        )
    )
    for rank_idx, fp in enumerate(finishers, start=1):
        target_medal = _medal_for_rank(rank_idx, total_contestants)
        if fp.finish_rank != rank_idx or fp.medal != target_medal:
            fp.finish_rank = rank_idx
            fp.medal = target_medal
            changed = True

    unfinished = [p for p in joined_parts if p.all_solved_at is None]

    # Match stays open while any joined player is still solving.
    # It completes only when:
    # 1) EVERY active joined player finishes solving all questions, OR
    # 2) duration timer expires, OR
    # 3) no active joined players remain (everyone left/forfeited)
    should_complete = (
        (len(joined_parts) > 0 and len(unfinished) == 0)
        or timed_out
        or (len(joined_parts) == 0)
    )

    if should_complete:
        unfinished.sort(
            key=lambda p: (
                -int(p.solved_count or 0),
                _ensure_utc(p.updated_at) or ref_now,
                p.id,
            )
        )
        next_rank = len(finishers) + 1
        for up in unfinished:
            up.finish_rank = next_rank
            up.medal = "lost"
            next_rank += 1
            changed = True

        # Any participant who abandoned mid-match also keeps "lost"
        next_left_rank = next_rank
        for lp in match.participants:
            if lp.invite_status == "left":
                if lp.medal != "lost" or lp.finish_rank is None:
                    lp.medal = "lost"
                    lp.finish_rank = lp.finish_rank or next_left_rank
                    next_left_rank += 1
                    changed = True

        match.status = "completed"
        match.ended_at = expires_at if timed_out else ref_now
        changed = True

    if changed:
        db.commit()
        db.refresh(match)

    return changed


def compute_friendly_match_leaderboard_and_summary(
    db: Session,
    target_student_id: Optional[int] = None,
) -> Tuple[List[FriendlyMatchLeaderboardEntryOut], FriendlyMatchSummaryOut]:
    """Aggregate Friendly Match Gold/Silver/Bronze/Lost medals across all active students."""
    now = datetime.now(timezone.utc)

    # Flush any timed-out active matches so medals stay accurate
    in_prog_matches = (
        db.query(FriendlyMatch)
        .options(selectinload(FriendlyMatch.participants))
        .filter(FriendlyMatch.status == "in_progress")
        .all()
    )
    for m in in_prog_matches:
        _sync_match_state(db, m, now=now)

    students = (
        db.query(User)
        .filter(User.role == "student", User.is_active == True)  # noqa: E712
        .order_by(User.id.asc())
        .all()
    )

    rows = (
        db.query(FriendlyMatchParticipant, FriendlyMatch.ended_at, FriendlyMatch.created_at)
        .join(FriendlyMatch, FriendlyMatch.id == FriendlyMatchParticipant.match_id)
        .filter(
            FriendlyMatch.status == "completed",
            FriendlyMatchParticipant.invite_status.in_(["joined", "left"]),
        )
        .order_by(FriendlyMatch.ended_at.asc(), FriendlyMatch.id.asc())
        .all()
    )

    acc: Dict[int, Dict[str, Any]] = {}
    for s in students:
        acc[s.id] = {
            "student_id": s.id,
            "name": s.name,
            "is_online": _is_online(s.last_seen_at, now),
            "gold": 0,
            "silver": 0,
            "bronze": 0,
            "lost": 0,
            "total_matches": 0,
            "cur_streak": 0,
            "best_streak": 0,
        }

    for part, _ended_at, _created_at in rows:
        bucket = acc.get(part.student_id)
        if not bucket:
            continue
        medal = (part.medal or "lost").lower()
        bucket["total_matches"] += 1
        if medal == "gold":
            bucket["gold"] += 1
            bucket["cur_streak"] += 1
            bucket["best_streak"] = max(bucket["best_streak"], bucket["cur_streak"])
        else:
            if medal == "silver":
                bucket["silver"] += 1
            elif medal == "bronze":
                bucket["bronze"] += 1
            else:
                bucket["lost"] += 1
            bucket["cur_streak"] = 0

    unsorted = []
    for sid, data in acc.items():
        points = (
            data["gold"] * 100
            + data["silver"] * 60
            + data["bronze"] * 30
            + data["total_matches"] * 5
        )
        unsorted.append({**data, "points": points})

    unsorted.sort(
        key=lambda d: (
            -d["points"],
            -d["gold"],
            -d["silver"],
            -d["bronze"],
            -d["total_matches"],
            (d["name"] or "").lower(),
        )
    )

    total_ranked = len(unsorted)
    leaderboard: List[FriendlyMatchLeaderboardEntryOut] = []
    target_summary = FriendlyMatchSummaryOut(total_ranked_players=total_ranked)

    for idx, item in enumerate(unsorted, start=1):
        tier = _tier_from_points(item["points"], item["total_matches"])
        podium = item["gold"] + item["silver"] + item["bronze"]
        entry = FriendlyMatchLeaderboardEntryOut(
            rank=idx,
            student_id=item["student_id"],
            name=item["name"],
            is_online=item["is_online"],
            is_current_user=(item["student_id"] == target_student_id),
            tier_label=tier,
            rating_points=item["points"],
            gold_count=item["gold"],
            silver_count=item["silver"],
            bronze_count=item["bronze"],
            loss_count=item["lost"],
            total_matches=item["total_matches"],
            wins_count=item["gold"],
            win_streak=item["cur_streak"],
            best_streak=item["best_streak"],
        )
        leaderboard.append(entry)
        if target_student_id is not None and item["student_id"] == target_student_id:
            target_summary = FriendlyMatchSummaryOut(
                gold_count=item["gold"],
                silver_count=item["silver"],
                bronze_count=item["bronze"],
                loss_count=item["lost"],
                total_matches=item["total_matches"],
                wins_count=item["gold"],
                podium_count=podium,
                win_streak=item["cur_streak"],
                best_streak=item["best_streak"],
                rating_points=item["points"],
                global_rank=idx,
                total_ranked_players=total_ranked,
                tier_label=tier,
            )

    return leaderboard, target_summary


def build_friendly_match_profile_payload(db: Session, target_student_id: int) -> Dict[str, Any]:
    """Build friendly match medal summary & recent match list for Student Profile views."""
    _, summary = compute_friendly_match_leaderboard_and_summary(db, target_student_id)
    now = datetime.now(timezone.utc)

    recent_matches_rows = (
        db.query(FriendlyMatch)
        .options(selectinload(FriendlyMatch.participants).selectinload(FriendlyMatchParticipant.student))
        .join(FriendlyMatchParticipant, FriendlyMatchParticipant.match_id == FriendlyMatch.id)
        .filter(
            FriendlyMatch.status == "completed",
            FriendlyMatchParticipant.student_id == target_student_id,
            FriendlyMatchParticipant.invite_status.in_(["joined", "left"]),
        )
        .order_by(FriendlyMatch.ended_at.desc(), FriendlyMatch.id.desc())
        .limit(8)
        .all()
    )

    recent_list = []
    for m in recent_matches_rows:
        mine = next((p for p in m.participants if p.student_id == target_student_id), None)
        joined_count = sum(1 for p in m.participants if p.invite_status in ("joined", "left"))
        recent_list.append(
            {
                "match_id": m.id,
                "match_code": m.match_code,
                "title": m.title,
                "question_mode": m.question_mode,
                "difficulties": list(m.difficulties or []),
                "total_questions": len(m.question_ids or []),
                "player_count": joined_count,
                "medal": (mine.medal if mine else "lost") or "lost",
                "finish_rank": mine.finish_rank if mine else None,
                "solved_count": mine.solved_count if mine else 0,
                "elapsed_seconds": mine.elapsed_seconds if mine else 0,
                "ended_at": (_ensure_utc(m.ended_at) or _ensure_utc(m.updated_at) or now).isoformat(),
            }
        )

    return {
        **summary.model_dump(),
        "recent_matches": recent_list,
    }


def _serialize_invite_card(match: FriendlyMatch) -> FriendlyMatchInviteCardOut:
    joined_count = sum(1 for p in match.participants if p.invite_status == "joined")
    return FriendlyMatchInviteCardOut(
        match_id=match.id,
        match_code=match.match_code,
        title=match.title,
        creator_id=match.creator_id,
        creator_name=match.creator.name if match.creator else "Host",
        question_mode=match.question_mode,
        difficulties=list(match.difficulties or []),
        total_questions=len(match.question_ids or []),
        coding_count=match.coding_count or 0,
        sql_count=match.sql_count or 0,
        duration_minutes=match.duration_minutes or 20,
        joined_count=joined_count,
        max_players=match.max_players or 4,
        status=match.status,
        created_at=_ensure_utc(match.created_at),
    )


def _serialize_participant(
    p: FriendlyMatchParticipant,
    match: FriendlyMatch,
    viewer_id: int,
    now: datetime,
) -> FriendlyMatchParticipantOut:
    return FriendlyMatchParticipantOut(
        student_id=p.student_id,
        name=p.student.name if p.student else f"Student #{p.student_id}",
        is_online=_is_online(p.student.last_seen_at if p.student else None, now),
        is_creator=(p.student_id == match.creator_id),
        is_me=(p.student_id == viewer_id),
        invite_status=p.invite_status,
        solved_question_ids=list(p.solved_question_ids or []),
        solved_count=int(p.solved_count or 0),
        total_questions=int(p.total_questions or len(match.question_ids or [])),
        all_solved_at=_ensure_utc(p.all_solved_at),
        finish_rank=p.finish_rank,
        medal=p.medal,
        elapsed_seconds=int(p.elapsed_seconds or 0),
        joined_at=_ensure_utc(p.joined_at),
    )


def _participant_sort_key(p: FriendlyMatchParticipantOut):
    if p.invite_status == "joined":
        has_finish = 0 if p.finish_rank is not None else 1
        return (
            0,
            has_finish,
            p.finish_rank or 99,
            -p.solved_count,
            p.elapsed_seconds or 999999,
            (p.name or "").lower(),
        )
    order_map = {"invited": 1, "left": 2, "declined": 3}
    return (order_map.get(p.invite_status, 4), 1, 99, -p.solved_count, 999999, (p.name or "").lower())


def _serialize_match_detail(
    db: Session,
    match: FriendlyMatch,
    viewer_id: int,
    include_questions: bool = True,
) -> FriendlyMatchDetailOut:
    now = datetime.now(timezone.utc)
    _sync_match_state(db, match, now=now)

    my_part = next((p for p in match.participants if p.student_id == viewer_id), None)
    if not my_part:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not part of this Friendly Match room.",
        )

    parts_out = [
        _serialize_participant(p, match, viewer_id, now) for p in match.participants
    ]
    parts_out.sort(key=_participant_sort_key)

    remaining_seconds = 0
    if match.status == "in_progress" and match.started_at:
        expires = _ensure_utc(match.started_at) + timedelta(minutes=max(1, int(match.duration_minutes or 20)))
        remaining_seconds = max(0, int((expires - now).total_seconds()))

    questions_out: List[FriendlyMatchQuestionOut] = []
    if include_questions and (match.status in ("in_progress", "completed")) and match.question_ids:
        items = (
            db.query(QuestionBankItem)
            .filter(QuestionBankItem.id.in_(match.question_ids))
            .all()
        )
        by_id = {it.id: it for it in items}
        my_q_prog = dict(my_part.question_progress or {})

        for idx, qid in enumerate(match.question_ids):
            item = by_id.get(qid)
            if not item:
                continue
            _, topic, _, diff, rec_mins, _, _ = _extract_practice_meta(item)
            view = build_student_question_view(item)
            questions_out.append(
                FriendlyMatchQuestionOut(
                    id=item.id,
                    order_index=idx,
                    question_type=item.question_type,
                    subject=item.subject,
                    topic=topic,
                    difficulty=diff,
                    recommended_minutes=rec_mins,
                    marks=float(item.marks),
                    prompt=item.prompt,
                    payload=view["payload"],
                    my_progress=my_q_prog.get(str(item.id), {}),
                )
            )

    return FriendlyMatchDetailOut(
        id=match.id,
        match_code=match.match_code,
        title=match.title,
        creator_id=match.creator_id,
        creator_name=match.creator.name if match.creator else "Host",
        question_mode=match.question_mode,
        difficulties=list(match.difficulties or []),
        coding_topics=list(match.coding_topics or []),
        sql_topics=list(match.sql_topics or []),
        coding_count=int(match.coding_count or 0),
        sql_count=int(match.sql_count or 0),
        duration_minutes=int(match.duration_minutes or 20),
        max_players=int(match.max_players or 4),
        status=match.status,
        started_at=_ensure_utc(match.started_at),
        ended_at=_ensure_utc(match.ended_at),
        remaining_seconds=remaining_seconds,
        created_at=_ensure_utc(match.created_at),
        is_creator=(match.creator_id == viewer_id),
        my_invite_status=my_part.invite_status,
        my_medal=my_part.medal,
        my_finish_rank=my_part.finish_rank,
        participants=parts_out,
        questions=questions_out,
    )


@router.get("/meta", response_model=FriendlyMatchMetaOut)
def get_friendly_match_meta(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    student.last_seen_at = now
    db.commit()

    bank_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type.in_(["coding", "sql"]))
        .order_by(QuestionBankItem.id.asc())
        .all()
    )

    coding_topic_map: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"total": 0, "easy": 0, "medium": 0, "hard": 0}
    )
    sql_topic_map: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"total": 0, "easy": 0, "medium": 0, "hard": 0}
    )
    pool: List[FriendlyMatchQuestionPoolItemOut] = []
    coding_total = 0
    sql_total = 0

    for item in bank_items:
        _, topic, _, diff, _, _, _ = _extract_practice_meta(item)
        diff_norm = diff if diff in ("Easy", "Medium", "Hard") else "Medium"
        diff_key = diff_norm.lower()
        target_map = sql_topic_map if item.question_type == "sql" else coding_topic_map
        if item.question_type == "sql":
            sql_total += 1
        else:
            coding_total += 1

        target_map[topic]["total"] += 1
        target_map[topic][diff_key] += 1
        pool.append(
            FriendlyMatchQuestionPoolItemOut(
                id=item.id,
                question_type="sql" if item.question_type == "sql" else "coding",
                topic=topic,
                difficulty=diff_norm,
            )
        )

    coding_topics_out = [
        FriendlyMatchMetaTopicOut(topic=t, **counts)
        for t, counts in sorted(coding_topic_map.items(), key=lambda pair: pair[0].lower())
    ]
    sql_topics_out = [
        FriendlyMatchMetaTopicOut(topic=t, **counts)
        for t, counts in sorted(sql_topic_map.items(), key=lambda pair: pair[0].lower())
    ]

    _, my_summary = compute_friendly_match_leaderboard_and_summary(db, student.id)
    return FriendlyMatchMetaOut(
        coding_topics=coding_topics_out,
        sql_topics=sql_topics_out,
        coding_total=coding_total,
        sql_total=sql_total,
        question_pool=pool,
        my_summary=my_summary,
    )


@router.post("/presence", response_model=FriendlyMatchPresenceOut)
def heartbeat_presence(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    student.last_seen_at = now
    db.commit()

    cutoff = now - timedelta(seconds=ONLINE_WINDOW_SECONDS)
    online_count = (
        db.query(func.count(User.id))
        .filter(
            User.role == "student",
            User.is_active == True,  # noqa: E712
            User.id != student.id,
            User.last_seen_at >= cutoff,
        )
        .scalar()
        or 0
    )

    my_rows = (
        db.query(FriendlyMatch)
        .options(selectinload(FriendlyMatch.creator), selectinload(FriendlyMatch.participants))
        .join(FriendlyMatchParticipant, FriendlyMatchParticipant.match_id == FriendlyMatch.id)
        .filter(
            FriendlyMatchParticipant.student_id == student.id,
            FriendlyMatch.status.in_(["waiting", "in_progress"]),
            FriendlyMatchParticipant.invite_status.in_(["invited", "joined"]),
        )
        .order_by(FriendlyMatch.created_at.desc())
        .all()
    )

    pending_invites: List[FriendlyMatchInviteCardOut] = []
    active_matches: List[FriendlyMatchInviteCardOut] = []

    for m in my_rows:
        if m.status == "in_progress":
            _sync_match_state(db, m, now=now)
            if m.status != "in_progress":
                continue
        part = next((p for p in m.participants if p.student_id == student.id), None)
        if not part:
            continue
        if part.invite_status == "invited" and m.status == "waiting":
            pending_invites.append(_serialize_invite_card(m))
        elif part.invite_status == "joined" and m.status in ("waiting", "in_progress"):
            active_matches.append(_serialize_invite_card(m))

    return FriendlyMatchPresenceOut(
        online_count=int(online_count),
        pending_invites=pending_invites,
        active_matches=active_matches,
    )


@router.get("/online-players", response_model=List[OnlineStudentOut])
def list_online_players(
    search: Optional[str] = Query(default=None),
    online_only: bool = Query(default=False),
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    student.last_seen_at = now
    db.commit()

    peers = (
        db.query(User)
        .filter(
            User.role == "student",
            User.is_active == True,  # noqa: E712
            User.id != student.id,
        )
        .all()
    )

    leaderboard, _ = compute_friendly_match_leaderboard_and_summary(db, student.id)
    lb_by_id = {e.student_id: e for e in leaderboard}

    solved_rows = (
        db.query(CodingPracticeProgress.student_id, func.count(CodingPracticeProgress.id))
        .filter(CodingPracticeProgress.status == "solved")
        .group_by(CodingPracticeProgress.student_id)
        .all()
    )
    solved_by_id = {sid: int(cnt) for sid, cnt in solved_rows}

    q = (search or "").strip().lower()
    results: List[OnlineStudentOut] = []
    for peer in peers:
        if q and q not in (peer.name or "").lower():
            continue
        is_on = _is_online(peer.last_seen_at, now)
        if online_only and not is_on:
            continue
        lb = lb_by_id.get(peer.id)
        results.append(
            OnlineStudentOut(
                id=peer.id,
                name=peer.name,
                is_online=is_on,
                last_seen_at=_ensure_utc(peer.last_seen_at),
                gold_count=lb.gold_count if lb else 0,
                silver_count=lb.silver_count if lb else 0,
                bronze_count=lb.bronze_count if lb else 0,
                total_matches=lb.total_matches if lb else 0,
                total_solved=solved_by_id.get(peer.id, 0),
            )
        )

    results.sort(
        key=lambda r: (
            0 if r.is_online else 1,
            -(_ensure_utc(r.last_seen_at).timestamp() if r.last_seen_at else 0),
            -r.gold_count,
            -r.total_solved,
            r.name.lower(),
        )
    )
    return results


@router.post("", response_model=FriendlyMatchDetailOut, status_code=status.HTTP_201_CREATED)
def create_friendly_match(
    payload: FriendlyMatchCreateRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    student.last_seen_at = now

    allowed_diffs = set(payload.difficulties or ["Easy", "Medium", "Hard"])
    need_coding = payload.coding_count if payload.question_mode in ("coding", "both") else 0
    need_sql = payload.sql_count if payload.question_mode in ("sql", "both") else 0

    if payload.question_mode == "coding" and need_coding < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please select at least 1 Coding question.",
        )
    if payload.question_mode == "sql" and need_sql < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please select at least 1 SQL question.",
        )
    if payload.question_mode == "both" and (need_coding < 1 or need_sql < 1):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="For Hybrid Coding + SQL matches, select at least 1 Coding question and 1 SQL question.",
        )

    if need_coding + need_sql > 12:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A friendly match can have at most 12 questions total.",
        )

    coding_topic_set = {t.strip().lower() for t in (payload.coding_topics or []) if t.strip()}
    sql_topic_set = {t.strip().lower() for t in (payload.sql_topics or []) if t.strip()}

    bank_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type.in_(["coding", "sql"]))
        .all()
    )

    coding_pool: List[QuestionBankItem] = []
    sql_pool: List[QuestionBankItem] = []

    for item in bank_items:
        _, topic, _, diff, _, _, _ = _extract_practice_meta(item)
        if diff not in allowed_diffs:
            continue
        if item.question_type == "coding":
            if coding_topic_set and topic.strip().lower() not in coding_topic_set:
                continue
            coding_pool.append(item)
        elif item.question_type == "sql":
            if sql_topic_set and topic.strip().lower() not in sql_topic_set:
                continue
            sql_pool.append(item)

    if need_coding > len(coding_pool):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only {len(coding_pool)} Coding questions match your selected topics & difficulties.",
        )
    if need_sql > len(sql_pool):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only {len(sql_pool)} SQL questions match your selected topics & difficulties.",
        )

    chosen_coding = random.sample(coding_pool, need_coding) if need_coding > 0 else []
    chosen_sql = random.sample(sql_pool, need_sql) if need_sql > 0 else []
    chosen_items = chosen_coding + chosen_sql
    question_ids = [it.id for it in chosen_items]

    # Deduplicate up to 3 invited opponents
    clean_invites: List[int] = []
    seen_ids: Set[int] = {student.id}
    for raw_sid in payload.invited_student_ids or []:
        sid = int(raw_sid)
        if sid not in seen_ids:
            seen_ids.add(sid)
            clean_invites.append(sid)
        if len(clean_invites) >= 3:
            break

    valid_peers: List[User] = []
    if clean_invites:
        valid_peers = (
            db.query(User)
            .filter(
                User.id.in_(clean_invites),
                User.role == "student",
                User.is_active == True,  # noqa: E712
            )
            .all()
        )

    match = FriendlyMatch(
        match_code=_generate_match_code(db),
        title=payload.title.strip(),
        creator_id=student.id,
        question_mode=payload.question_mode,
        difficulties=list(allowed_diffs),
        coding_topics=list(payload.coding_topics or []),
        sql_topics=list(payload.sql_topics or []),
        coding_count=need_coding,
        sql_count=need_sql,
        duration_minutes=payload.duration_minutes,
        max_players=4,
        question_ids=question_ids,
        status="waiting",
    )
    db.add(match)
    db.flush()

    creator_part = FriendlyMatchParticipant(
        match_id=match.id,
        student_id=student.id,
        invite_status="joined",
        solved_question_ids=[],
        question_progress={},
        solved_count=0,
        total_questions=len(question_ids),
    )
    db.add(creator_part)

    for peer in valid_peers:
        db.add(
            FriendlyMatchParticipant(
                match_id=match.id,
                student_id=peer.id,
                invite_status="invited",
                solved_question_ids=[],
                question_progress={},
                solved_count=0,
                total_questions=len(question_ids),
            )
        )

    db.commit()

    hydrated = (
        db.query(FriendlyMatch)
        .options(
            selectinload(FriendlyMatch.creator),
            selectinload(FriendlyMatch.participants).selectinload(FriendlyMatchParticipant.student),
        )
        .filter(FriendlyMatch.id == match.id)
        .first()
    )
    return _serialize_match_detail(db, hydrated, student.id, include_questions=False)


@router.get("/history", response_model=FriendlyMatchHistoryResponse)
def get_friendly_match_history(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    leaderboard, my_summary = compute_friendly_match_leaderboard_and_summary(db, student.id)

    matches = (
        db.query(FriendlyMatch)
        .options(selectinload(FriendlyMatch.participants).selectinload(FriendlyMatchParticipant.student))
        .join(FriendlyMatchParticipant, FriendlyMatchParticipant.match_id == FriendlyMatch.id)
        .filter(
            FriendlyMatch.status == "completed",
            FriendlyMatchParticipant.student_id == student.id,
            FriendlyMatchParticipant.invite_status.in_(["joined", "left"]),
        )
        .order_by(FriendlyMatch.ended_at.desc(), FriendlyMatch.id.desc())
        .limit(40)
        .all()
    )

    history_out: List[FriendlyMatchHistoryEntryOut] = []
    for m in matches:
        parts_out = [
            _serialize_participant(p, m, student.id, now)
            for p in m.participants
            if p.invite_status in ("joined", "left")
        ]
        parts_out.sort(key=_participant_sort_key)
        mine = next((p for p in parts_out if p.student_id == student.id), None)
        history_out.append(
            FriendlyMatchHistoryEntryOut(
                match_id=m.id,
                match_code=m.match_code,
                title=m.title,
                question_mode=m.question_mode,
                difficulties=list(m.difficulties or []),
                coding_count=int(m.coding_count or 0),
                sql_count=int(m.sql_count or 0),
                total_questions=len(m.question_ids or []),
                duration_minutes=int(m.duration_minutes or 20),
                player_count=len(parts_out),
                my_rank=mine.finish_rank if mine else None,
                my_medal=mine.medal if mine else "lost",
                my_solved_count=mine.solved_count if mine else 0,
                my_elapsed_seconds=mine.elapsed_seconds if mine else 0,
                started_at=_ensure_utc(m.started_at),
                ended_at=_ensure_utc(m.ended_at),
                participants=parts_out,
            )
        )

    return FriendlyMatchHistoryResponse(
        summary=my_summary,
        matches=history_out,
        leaderboard=leaderboard,
    )


@router.post("/join-by-code", response_model=FriendlyMatchDetailOut)
def join_friendly_match_by_code(
    payload: FriendlyMatchJoinByCodeRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    code = payload.match_code.strip().upper()
    if not code.startswith("FM-") and len(code) == 4:
        code = f"FM-{code}"

    match = (
        db.query(FriendlyMatch)
        .options(
            selectinload(FriendlyMatch.creator),
            selectinload(FriendlyMatch.participants).selectinload(FriendlyMatchParticipant.student),
        )
        .filter(func.upper(FriendlyMatch.match_code) == code)
        .first()
    )
    if not match:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No Friendly Match room found with that code.",
        )

    existing = next((p for p in match.participants if p.student_id == student.id), None)
    if match.status != "waiting" and not (existing and existing.invite_status == "joined"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This match has already started or ended.",
        )

    joined_count = sum(1 for p in match.participants if p.invite_status == "joined")
    if existing:
        if existing.invite_status != "joined":
            if joined_count >= (match.max_players or 4):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This Friendly Match room is already full (4 players max).",
                )
            existing.invite_status = "joined"
            existing.joined_at = datetime.now(timezone.utc)
    else:
        if joined_count >= (match.max_players or 4):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This Friendly Match room is already full (4 players max).",
            )
        db.add(
            FriendlyMatchParticipant(
                match_id=match.id,
                student_id=student.id,
                invite_status="joined",
                solved_question_ids=[],
                question_progress={},
                solved_count=0,
                total_questions=len(match.question_ids or []),
            )
        )

    db.commit()
    db.refresh(match)
    return _serialize_match_detail(db, match, student.id, include_questions=(match.status != "waiting"))


def _get_match_for_player(db: Session, match_id: int) -> FriendlyMatch:
    match = (
        db.query(FriendlyMatch)
        .options(
            selectinload(FriendlyMatch.creator),
            selectinload(FriendlyMatch.participants).selectinload(FriendlyMatchParticipant.student),
        )
        .filter(FriendlyMatch.id == match_id)
        .first()
    )
    if not match:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Friendly Match not found.")
    return match


@router.get("/{match_id}", response_model=FriendlyMatchDetailOut)
def get_friendly_match_detail(
    match_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    student.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    match = _get_match_for_player(db, match_id)
    return _serialize_match_detail(db, match, student.id, include_questions=True)


@router.post("/{match_id}/invite", response_model=FriendlyMatchDetailOut)
def invite_players_to_match(
    match_id: int,
    payload: FriendlyMatchInviteRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    if match.creator_id != student.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the match creator can send invites.",
        )
    if match.status != "waiting":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot invite players after the match has started.",
        )

    joined_count = sum(1 for p in match.participants if p.invite_status == "joined")
    if joined_count >= (match.max_players or 4):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Room already has 4 joined players.",
        )

    by_sid = {p.student_id: p for p in match.participants}
    valid_peers = (
        db.query(User)
        .filter(
            User.id.in_(payload.student_ids),
            User.role == "student",
            User.is_active == True,  # noqa: E712
            User.id != student.id,
        )
        .all()
    )

    for peer in valid_peers:
        existing = by_sid.get(peer.id)
        if existing:
            if existing.invite_status in ("declined", "left"):
                existing.invite_status = "invited"
        else:
            db.add(
                FriendlyMatchParticipant(
                    match_id=match.id,
                    student_id=peer.id,
                    invite_status="invited",
                    solved_question_ids=[],
                    question_progress={},
                    solved_count=0,
                    total_questions=len(match.question_ids or []),
                )
            )

    db.commit()
    refreshed = _get_match_for_player(db, match.id)
    return _serialize_match_detail(db, refreshed, student.id, include_questions=False)


@router.post("/{match_id}/respond", response_model=FriendlyMatchDetailOut)
def respond_to_match_invite(
    match_id: int,
    payload: FriendlyMatchRespondRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    part = next((p for p in match.participants if p.student_id == student.id), None)
    if not part:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="You were not invited to this match.",
        )
    if match.status != "waiting" and payload.action == "accept" and part.invite_status != "joined":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This match lobby is no longer accepting players.",
        )

    if payload.action == "accept":
        joined_count = sum(
            1 for p in match.participants if p.invite_status == "joined" and p.student_id != student.id
        )
        if joined_count >= (match.max_players or 4):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Room already reached maximum 4 players.",
            )
        part.invite_status = "joined"
        part.joined_at = datetime.now(timezone.utc)
    else:
        part.invite_status = "declined"

    db.commit()
    refreshed = _get_match_for_player(db, match.id)
    return _serialize_match_detail(db, refreshed, student.id, include_questions=(refreshed.status != "waiting"))


@router.post("/{match_id}/start", response_model=FriendlyMatchDetailOut)
def start_friendly_match(
    match_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    if match.creator_id != student.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the host can start the friendly match.",
        )
    if match.status != "waiting":
        return _serialize_match_detail(db, match, student.id, include_questions=True)

    joined_parts = [p for p in match.participants if p.invite_status == "joined"]
    if len(joined_parts) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Wait for at least 1 other online player to join (2 to 4 players required).",
        )
    if len(joined_parts) > 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Maximum 4 players allowed in a friendly match.",
        )

    # Clear pending unaccepted invites once match starts
    for p in match.participants:
        if p.invite_status == "invited":
            p.invite_status = "declined"

    match.status = "in_progress"
    match.started_at = datetime.now(timezone.utc)
    db.commit()

    refreshed = _get_match_for_player(db, match.id)
    return _serialize_match_detail(db, refreshed, student.id, include_questions=True)


@router.post("/{match_id}/cancel", response_model=FriendlyMatchDetailOut)
def cancel_friendly_match(
    match_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    if match.creator_id != student.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the host can cancel a waiting room.",
        )
    if match.status != "waiting":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only waiting lobbies can be cancelled.",
        )
    match.status = "cancelled"
    match.ended_at = datetime.now(timezone.utc)
    db.commit()
    refreshed = _get_match_for_player(db, match.id)
    return _serialize_match_detail(db, refreshed, student.id, include_questions=False)


@router.post("/{match_id}/leave", response_model=FriendlyMatchDetailOut)
def leave_friendly_match(
    match_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    part = next((p for p in match.participants if p.student_id == student.id), None)
    if not part:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not a participant.")

    if match.status == "waiting":
        if match.creator_id == student.id:
            match.status = "cancelled"
            match.ended_at = datetime.now(timezone.utc)
        else:
            part.invite_status = "left"
    elif match.status == "in_progress":
        if part.all_solved_at is None:
            part.invite_status = "left"
            part.medal = "lost"
            _sync_match_state(db, match)
    db.commit()
    refreshed = _get_match_for_player(db, match.id)
    return _serialize_match_detail(db, refreshed, student.id, include_questions=True)


@router.post("/{match_id}/questions/{bank_item_id}/submit", response_model=FriendlyMatchDetailOut)
def submit_friendly_match_question(
    match_id: int,
    bank_item_id: int,
    payload: FriendlyMatchSubmitRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    match = _get_match_for_player(db, match_id)
    _sync_match_state(db, match, now=now)

    if match.status != "in_progress":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Match is not currently in progress.",
        )

    part = next((p for p in match.participants if p.student_id == student.id), None)
    if not part or part.invite_status != "joined":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active player in this match.",
        )

    if bank_item_id not in (match.question_ids or []):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question is not part of this match.",
        )

    is_accepted = payload.total_count > 0 and payload.passed_count >= payload.total_count
    solved_ids = list(part.solved_question_ids or [])
    q_prog = dict(part.question_progress or {})
    prev_entry = dict(q_prog.get(str(bank_item_id)) or {})

    already_solved_here = bank_item_id in solved_ids
    next_status = "solved" if (is_accepted or already_solved_here) else "attempted"

    q_prog[str(bank_item_id)] = {
        "status": next_status,
        "passed_count": max(int(prev_entry.get("passed_count") or 0), int(payload.passed_count)),
        "total_count": max(int(prev_entry.get("total_count") or 0), int(payload.total_count)),
        "code": payload.code,
        "solved_at": (
            prev_entry.get("solved_at")
            or (now.isoformat() if next_status == "solved" else None)
        ),
    }
    part.question_progress = q_prog

    newly_solved = False
    if is_accepted and not already_solved_here:
        solved_ids.append(bank_item_id)
        part.solved_question_ids = solved_ids
        newly_solved = True

    part.solved_count = len(solved_ids)
    part.total_questions = len(match.question_ids or [])

    started = _ensure_utc(match.started_at) or now
    elapsed_from_start = max(0, int((now - started).total_seconds()))
    part.elapsed_seconds = max(int(payload.elapsed_seconds or 0), elapsed_from_start)

    # First time this participant solved EVERY question in the match -> assign chronological rank & medal!
    newly_finished_podium = False
    if part.solved_count >= part.total_questions and part.total_questions > 0 and part.all_solved_at is None:
        part.all_solved_at = now
        total_contestants = max(
            2, sum(1 for other in match.participants if other.invite_status in ("joined", "left"))
        )
        existing_finishers = sum(
            1
            for other in match.participants
            if other.invite_status == "joined" and other.id != part.id and other.all_solved_at is not None
        )
        rank = existing_finishers + 1
        part.finish_rank = rank
        part.medal = _medal_for_rank(rank, total_contestants)
        newly_finished_podium = True

    # Also sync to student's overall CodingPracticeProgress if they solved it cleanly
    if is_accepted:
        practice_prog = (
            db.query(CodingPracticeProgress)
            .filter(
                CodingPracticeProgress.student_id == student.id,
                CodingPracticeProgress.bank_item_id == bank_item_id,
            )
            .first()
        )
        if practice_prog is None:
            practice_prog = CodingPracticeProgress(
                student_id=student.id,
                bank_item_id=bank_item_id,
                status="solved",
                best_passed_count=payload.passed_count,
                total_count=payload.total_count,
                last_code=payload.code,
                attempts_count=1,
                last_elapsed_seconds=elapsed_from_start,
                best_elapsed_seconds=elapsed_from_start,
                solved_at=now,
            )
            db.add(practice_prog)
        else:
            practice_prog.attempts_count = int(practice_prog.attempts_count or 0) + 1
            practice_prog.best_passed_count = max(
                int(practice_prog.best_passed_count or 0), int(payload.passed_count)
            )
            practice_prog.total_count = max(
                int(practice_prog.total_count or 0), int(payload.total_count)
            )
            practice_prog.last_code = payload.code
            if practice_prog.status not in ("solved", "revisit"):
                practice_prog.status = "solved"
                practice_prog.solved_at = now

    created_messages: List[FriendlyMatchMessage] = []
    if newly_solved:
        q_item = db.get(QuestionBankItem, bank_item_id)
        q_title = f"Question #{bank_item_id}"
        q_type = "coding"
        q_diff = "Medium"
        if q_item:
            q_title, _, _, q_diff, _, _, _ = _extract_practice_meta(q_item)
            q_type = q_item.question_type
        q_order = (match.question_ids or []).index(bank_item_id) + 1 if bank_item_id in (match.question_ids or []) else 1

        solve_msg = FriendlyMatchMessage(
            match_id=match.id,
            student_id=student.id,
            sender_name=student.name,
            message_type="podium" if newly_finished_podium else "problem_solved",
            content=(
                f"{student.name} finished all {part.total_questions} problems and claimed #{part.finish_rank} ({str(part.medal).upper()})!"
                if newly_finished_podium
                else f"{student.name} solved Q{q_order}: {q_title} ({part.solved_count}/{part.total_questions})"
            ),
            meta={
                "student_id": student.id,
                "student_name": student.name,
                "question_id": bank_item_id,
                "question_order": q_order,
                "question_title": q_title,
                "question_type": q_type,
                "difficulty": q_diff,
                "solved_count": part.solved_count,
                "total_questions": part.total_questions,
                "medal": part.medal if newly_finished_podium else None,
                "finish_rank": part.finish_rank if newly_finished_podium else None,
            },
        )
        db.add(solve_msg)
        created_messages.append(solve_msg)

    db.commit()

    refreshed = _get_match_for_player(db, match.id)
    became_completed = _sync_match_state(db, refreshed, now=now)

    # Clear active code-typing pulse and broadcast solve announcement to everyone in match room
    _match_hub.clear_all_typing_for_user(match.id, student.id)
    for cm in created_messages:
        db.refresh(cm)
        _match_hub.broadcast_from_sync(
            match.id,
            {
                "type": "problem_solved",
                "message": _serialize_message(cm),
            },
        )
    if became_completed or refreshed.status == "completed":
        _match_hub.broadcast_from_sync(
            match.id,
            {
                "type": "match_completed",
                "match_id": refreshed.id,
            },
        )
    _match_hub.broadcast_from_sync(
        match.id,
        {
            "type": "typing_update",
            "typing_users": _match_hub.get_typing_users(match.id),
        },
    )

    return _serialize_match_detail(db, refreshed, student.id, include_questions=True)


@router.get("/{match_id}/chat", response_model=FriendlyMatchCommsStateOut)
def get_match_comms_state(
    match_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    is_member = any(p.student_id == student.id for p in match.participants)
    if not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not part of this Friendly Match room.",
        )

    msgs = (
        db.query(FriendlyMatchMessage)
        .filter(FriendlyMatchMessage.match_id == match_id)
        .order_by(FriendlyMatchMessage.id.asc())
        .limit(120)
        .all()
    )
    return FriendlyMatchCommsStateOut(
        messages=[FriendlyMatchMessageOut(**_serialize_message(m)) for m in msgs],
        typing_users=[FriendlyMatchTypingUserOut(**t) for t in _match_hub.get_typing_users(match_id)],
        voice_states=[FriendlyMatchVoiceStateOut(**v) for v in _match_hub.get_voice_states(match_id)],
    )


@router.post("/{match_id}/chat", response_model=FriendlyMatchMessageOut, status_code=status.HTTP_201_CREATED)
def post_match_chat_message(
    match_id: int,
    payload: FriendlyMatchMessageCreateRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    clean = payload.content.strip()
    if not clean:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message cannot be empty.")

    match = _get_match_for_player(db, match_id)
    is_member = any(p.student_id == student.id for p in match.participants)
    if not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not part of this Friendly Match room.",
        )

    msg = FriendlyMatchMessage(
        match_id=match_id,
        student_id=student.id,
        sender_name=student.name,
        message_type="chat",
        content=clean,
        meta={},
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)

    _match_hub.set_typing(match_id, student.id, student.name, "chat", False)
    serialized = _serialize_message(msg)
    _match_hub.broadcast_from_sync(match_id, {"type": "chat_message", "message": serialized})
    _match_hub.broadcast_from_sync(
        match_id,
        {"type": "typing_update", "typing_users": _match_hub.get_typing_users(match_id)},
    )
    return FriendlyMatchMessageOut(**serialized)


@router.post("/{match_id}/typing", response_model=List[FriendlyMatchTypingUserOut])
def post_match_typing_state(
    match_id: int,
    payload: FriendlyMatchTypingRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = _get_match_for_player(db, match_id)
    is_member = any(p.student_id == student.id for p in match.participants)
    if not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not part of this Friendly Match room.",
        )
    typing_users = _match_hub.set_typing(
        match_id,
        student.id,
        student.name,
        payload.scope,
        payload.is_typing,
    )
    _match_hub.broadcast_from_sync(match_id, {"type": "typing_update", "typing_users": typing_users})
    return [FriendlyMatchTypingUserOut(**t) for t in typing_users]


@router.websocket("/{match_id}/ws")
async def friendly_match_websocket(
    websocket: WebSocket,
    match_id: int,
    token: str = Query(default=""),
):
    if not token:
        await websocket.close(code=4401)
        return

    try:
        payload = decode_access_token(token)
        user_id = int(payload.get("sub", ""))
    except (jwt.PyJWTError, ValueError):
        await websocket.close(code=4401)
        return

    db = SessionLocal()
    try:
        student = db.get(User, user_id)
        if not student or not student.is_active or student.role != "student":
            await websocket.close(code=4403)
            return

        part = (
            db.query(FriendlyMatchParticipant)
            .filter(
                FriendlyMatchParticipant.match_id == match_id,
                FriendlyMatchParticipant.student_id == student.id,
            )
            .first()
        )
        if not part:
            await websocket.close(code=4403)
            return

        student_name = student.name
        participant_ids = {
            row[0]
            for row in db.query(FriendlyMatchParticipant.student_id)
            .filter(FriendlyMatchParticipant.match_id == match_id)
            .all()
        }
        initial_msgs = (
            db.query(FriendlyMatchMessage)
            .filter(FriendlyMatchMessage.match_id == match_id)
            .order_by(FriendlyMatchMessage.id.asc())
            .limit(120)
            .all()
        )
        serialized_msgs = [_serialize_message(m) for m in initial_msgs]
    finally:
        db.close()

    await websocket.accept()
    _match_hub.register_ws(match_id, user_id, websocket)

    try:
        await websocket.send_json(
            {
                "type": "room_snapshot",
                "messages": serialized_msgs,
                "typing_users": _match_hub.get_typing_users(match_id),
                "voice_states": _match_hub.get_voice_states(match_id),
            }
        )

        while True:
            data = await websocket.receive_json()
            ev_type = str(data.get("type") or "").strip()

            if ev_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if ev_type == "typing_state":
                scope = "code" if data.get("scope") == "code" else "chat"
                is_typing = bool(data.get("is_typing", False))
                typing_users = _match_hub.set_typing(match_id, user_id, student_name, scope, is_typing)
                await _match_hub.broadcast(
                    match_id,
                    {"type": "typing_update", "typing_users": typing_users},
                )
                continue

            if ev_type == "chat_message":
                content = str(data.get("content") or "").strip()
                if not content or len(content) > 1000:
                    continue

                def _save_chat():
                    msg_db = SessionLocal()
                    try:
                        msg = FriendlyMatchMessage(
                            match_id=match_id,
                            student_id=user_id,
                            sender_name=student_name,
                            message_type="chat",
                            content=content,
                            meta={},
                        )
                        msg_db.add(msg)
                        msg_db.commit()
                        msg_db.refresh(msg)
                        return _serialize_message(msg)
                    finally:
                        msg_db.close()

                serialized = await asyncio.to_thread(_save_chat)
                _match_hub.set_typing(match_id, user_id, student_name, "chat", False)
                await _match_hub.broadcast(match_id, {"type": "chat_message", "message": serialized})
                await _match_hub.broadcast(
                    match_id,
                    {"type": "typing_update", "typing_users": _match_hub.get_typing_users(match_id)},
                )
                continue

            if ev_type == "voice_state":
                voice_states = _match_hub.set_voice_state(
                    match_id,
                    user_id,
                    student_name,
                    bool(data.get("in_voice", False)),
                    bool(data.get("muted", True)),
                    bool(data.get("speaking", False)),
                )
                await _match_hub.broadcast(
                    match_id,
                    {
                        "type": "voice_update",
                        "actor_student_id": user_id,
                        "voice_states": voice_states,
                    },
                )
                continue

            if ev_type == "webrtc_signal":
                target_id = data.get("target_student_id")
                try:
                    target_int = int(target_id)
                except (TypeError, ValueError):
                    continue
                if target_int == user_id or target_int not in participant_ids:
                    continue
                await _match_hub.send_to_player(
                    match_id,
                    target_int,
                    {
                        "type": "webrtc_signal",
                        "from_student_id": user_id,
                        "from_name": student_name,
                        "signal_type": data.get("signal_type"),
                        "payload": data.get("payload"),
                    },
                )
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        had_voice = _match_hub.unregister_ws(match_id, user_id, websocket)
        await _match_hub.broadcast(
            match_id,
            {"type": "typing_update", "typing_users": _match_hub.get_typing_users(match_id)},
        )
        if had_voice:
            await _match_hub.broadcast(
                match_id,
                {
                    "type": "voice_update",
                    "actor_student_id": user_id,
                    "voice_states": _match_hub.get_voice_states(match_id),
                },
            )
