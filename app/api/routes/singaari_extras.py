from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import require_student
from app.api.routes.singaari import (
    _get_or_create_settings,
    _get_or_create_streak,
    _get_or_create_xp,
)
from app.db.session import get_db
from app.models.entities import (
    CodingPracticeProgress,
    CustomMilestone,
    FriendlyMatch,
    FriendlyMatchParticipant,
    HintLadderProgress,
    ObjectivePracticeProgress,
    QuestionBankItem,
    Reflection,
    RevisionCard,
    SingaariChatMessageRow,
    SingaariChatSession,
    SingaariFeedback,
    SpacedRepetitionItem,
    StudyPlan,
    User,
)
from app.services.llm_gateway import (
    AllKeysExhaustedError,
    RateLimitExceededError,
    get_llm_gateway,
)
from app.services.llm_gateway.base import LLMMessage, LLMProviderError, LLMRequest
from app.services.singaari_prompt import build_singaari_system_prompt
from app.services.singaari_sanitizer import sanitize_singaari_text
from app.services.sql_databases import get_sql_database_detail

router = APIRouter(prefix="/student/singaari", tags=["Singaari Part 7"])

OUTFIT_CATALOG = [
    {"id": "classic_hoodie", "name": "Indigo Hoodie", "unlock_type": "default", "requirement": 0, "description": "Default cozy study hoodie."},
    {"id": "sage_kurta", "name": "Sage Kurta", "unlock_type": "xp", "requirement": 50, "description": "Unlock at 50 XP."},
    {"id": "sky_sweater", "name": "Sky Knit Sweater", "unlock_type": "streak", "requirement": 3, "description": "Unlock with a 3-day streak."},
    {"id": "midnight_jacket", "name": "Midnight Jacket", "unlock_type": "xp", "requirement": 250, "description": "Unlock at 250 XP."},
    {"id": "royal_coder", "name": "Royal Blazer", "unlock_type": "streak", "requirement": 7, "description": "Unlock with a 7-day streak."},
]

ACCESSORY_CATALOG = [
    {"id": "pencil_bun", "name": "Study Pencil", "unlock_type": "default", "requirement": 0, "description": "Always ready to sketch logic."},
    {"id": "glasses", "name": "Focus Glasses", "unlock_type": "xp", "requirement": 100, "description": "Unlock at 100 XP."},
    {"id": "headphones", "name": "Focus Headphones", "unlock_type": "streak", "requirement": 3, "description": "Unlock with a 3-day streak."},
    {"id": "sparkle_clip", "name": "Starlight Clip", "unlock_type": "xp", "requirement": 200, "description": "Unlock at 200 XP."},
    {"id": "cup", "name": "Warm Tea Cup", "unlock_type": "streak", "requirement": 7, "description": "Unlock with a 7-day streak."},
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _auto_title(text: str) -> str:
    clean = sanitize_singaari_text(text, max_length=60)
    if not clean:
        return "Study Chat"
    words = clean.replace("\n", " ").split()
    title = " ".join(words[:6])
    return title[:58] + ("..." if len(words) > 6 else "")


def _unlocked(entry: dict, xp: int, best_streak: int) -> bool:
    if entry["unlock_type"] == "default":
        return True
    if entry["unlock_type"] == "xp":
        return xp >= entry["requirement"]
    if entry["unlock_type"] == "streak":
        return best_streak >= entry["requirement"]
    return False


def _build_problem_context_for_hint(item: QuestionBankItem) -> tuple[bool, str, str]:
    """Build an accurate, complete problem brief so hints strictly match this QuestionBankItem."""
    p = item.payload or {}
    is_sql = (item.question_type or "").lower() == "sql"
    lang_label = "SQL (PostgreSQL)" if is_sql else "Java"
    title = str(p.get("title") or item.prompt or item.topic or "Practice problem").strip()
    description = str(p.get("description") or item.prompt or "").strip()
    topic = str(item.topic or "").strip()
    constraints = p.get("constraints") or []
    examples = p.get("example_testcases") or []

    parts = [
        f"Language: {lang_label}",
        f"Title: {title}",
    ]
    if topic:
        parts.append(f"Topic: {topic}")
    if description:
        parts.append(f"Problem Statement:\n{description[:2200]}")

    if is_sql:
        db_key = str(p.get("database_key") or "").strip().lower()
        schema_sql = str(p.get("schema_sql") or "").strip()
        if not schema_sql and db_key:
            try:
                db_detail = get_sql_database_detail(db_key)
                if db_detail:
                    schema_sql = str(db_detail.get("schema_sql") or "")
                    parts.append(f"Database: {db_detail.get('name') or db_key}")
            except Exception:
                pass
        if schema_sql:
            parts.append(f"Exact Table Schema (use ONLY these table and column names):\n{schema_sql[:1800]}")
    else:
        method_def = p.get("method_definition") or {}
        if isinstance(method_def, dict) and method_def.get("methodName"):
            params = method_def.get("params") or []
            param_str = ", ".join(
                f"{pr.get('type', '')} {pr.get('name', '')}".strip()
                for pr in params
                if isinstance(pr, dict)
            )
            ret = method_def.get("returnType") or "void"
            parts.append(f"Java Method Signature: public {ret} {method_def.get('methodName')}({param_str})")
        starter = str(method_def.get("starter_code") or "").strip() if isinstance(method_def, dict) else ""
        if starter and not parts[-1].startswith("Java Method Signature"):
            parts.append(f"Starter Code:\n{starter[:600]}")

    if constraints:
        parts.append("Constraints:\n- " + "\n- ".join(str(c) for c in constraints[:6]))
    if examples:
        ex_lines = []
        for idx, ex in enumerate(examples[:2], start=1):
            if isinstance(ex, dict):
                ex_lines.append(
                    f"Example {idx}: Input={str(ex.get('input', ''))[:200]} | Output={str(ex.get('output', ''))[:200]}"
                )
        if ex_lines:
            parts.append("\n".join(ex_lines))

    return is_sql, title, "\n\n".join(parts)


async def _llm_single(
    prompt: str,
    language: str,
    max_tokens: int = 380,
    fallback: str = "",
    temperature: float = 0.4,
) -> str:
    gateway = get_llm_gateway()
    sys_prompt = build_singaari_system_prompt(language=language, context={"current_page": "Learning Support"})
    try:
        resp = await gateway.complete(
            LLMRequest(
                messages=[
                    LLMMessage(role="system", content=sys_prompt),
                    LLMMessage(role="user", content=prompt),
                ],
                max_tokens=max_tokens,
                temperature=temperature,
                timeout_seconds=14.0,
            )
        )
        safe = sanitize_singaari_text(resp.text, max_length=1500)
        if safe:
            return safe
    except (AllKeysExhaustedError, LLMProviderError):
        pass
    return sanitize_singaari_text(fallback)


# ---- Pydantic payloads ----

class SessionCreateReq(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: Optional[str] = Field(None, max_length=120)
    language: Literal["en", "ta"] = "en"


class SessionRenameReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class SessionChatReq(BaseModel):
    message: str = Field(..., min_length=1, max_length=1500)
    language: Literal["en", "ta"] = "en"
    explain_level: Optional[Literal["simple", "normal", "interview"]] = None
    attached_code: Optional[str] = Field(None, max_length=4000)
    code_language: Optional[str] = Field(None, max_length=20)
    last_error: Optional[str] = Field(None, max_length=1000)
    current_page: Optional[str] = Field(None, max_length=120)


class ExplainErrorReq(BaseModel):
    code: str = Field(..., max_length=5000)
    error_message: str = Field(..., max_length=1500)
    language: Literal["java", "sql"] = "java"
    reply_language: Literal["en", "ta"] = "en"
    problem_title: Optional[str] = Field(None, max_length=160)


class CodeReviewReq(BaseModel):
    code: str = Field(..., max_length=5000)
    language: Literal["java", "sql"] = "java"
    reply_language: Literal["en", "ta"] = "en"
    problem_title: Optional[str] = Field(None, max_length=160)


class ExplainSimplyReq(BaseModel):
    concept: str = Field(..., min_length=2, max_length=200)
    level: Literal["simple", "normal", "interview"] = "simple"
    reply_language: Literal["en", "ta"] = "en"


class HintUnlockReq(BaseModel):
    reply_language: Literal["en", "ta"] = "en"


class GenerateCardsReq(BaseModel):
    bank_item_id: Optional[int] = None
    source_type: Literal["java", "sql", "mcq", "concept"] = "java"
    topic: str = Field("General", max_length=120)
    title: str = Field("", max_length=180)
    outcome: Literal["solved", "failed", "wrong_mcq"] = "solved"
    due_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    reply_language: Literal["en", "ta"] = "en"


class ReviewCardReq(BaseModel):
    remembered: bool
    today_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")


class StudyPlanReq(BaseModel):
    title: str = Field(..., min_length=2, max_length=140)
    focus_track: Literal["java", "sql", "mcq", "both"] = "both"
    target_date: Optional[str] = None
    items: List[str] = Field(default_factory=list)


class ReflectionReq(BaseModel):
    date_key: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    learned_note: str = Field("", max_length=600)
    stuck_note: str = Field("", max_length=600)
    next_step_note: str = Field("", max_length=600)


class FeedbackReq(BaseModel):
    category: Literal["general", "helpful", "bug", "tone"] = "general"
    rating: int = Field(5, ge=1, le=5)
    comment: str = Field("", max_length=800)


class MilestoneReq(BaseModel):
    title: str = Field(..., min_length=2, max_length=120)
    target_metric: Literal["total_solved", "streak", "xp"] = "total_solved"
    target_value: int = Field(10, ge=1, le=10000)


# ---- 1. Everyday Titled Chat Sessions ----

@router.get("/sessions")
def list_chat_sessions(
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    sessions = (
        db.query(SingaariChatSession)
        .filter(SingaariChatSession.student_id == current_student.id)
        .order_by(SingaariChatSession.date_key.desc(), SingaariChatSession.updated_at.desc())
        .limit(80)
        .all()
    )
    out = []
    for s in sessions:
        count = db.query(SingaariChatMessageRow).filter(SingaariChatMessageRow.session_id == s.id).count()
        out.append({
            "id": s.id,
            "date_key": s.date_key,
            "title": sanitize_singaari_text(s.title, 120),
            "language": s.language,
            "message_count": count,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        })
    return {"sessions": out}


@router.post("/sessions")
def create_chat_session(
    payload: SessionCreateReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    title = sanitize_singaari_text(payload.title or "New Study Chat", 120) or "New Study Chat"
    s = SingaariChatSession(
        student_id=current_student.id,
        date_key=payload.date_key,
        title=title,
        language=payload.language,
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return {
        "id": s.id,
        "date_key": s.date_key,
        "title": s.title,
        "language": s.language,
        "messages": [],
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


@router.get("/sessions/{session_id}")
def get_chat_session(
    session_id: int,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    s = (
        db.query(SingaariChatSession)
        .filter(SingaariChatSession.id == session_id, SingaariChatSession.student_id == current_student.id)
        .first()
    )
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found.")
    return {
        "id": s.id,
        "date_key": s.date_key,
        "title": sanitize_singaari_text(s.title, 120),
        "language": s.language,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": sanitize_singaari_text(m.content),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in s.messages
        ],
    }


@router.patch("/sessions/{session_id}")
def rename_chat_session(
    session_id: int,
    payload: SessionRenameReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    s = (
        db.query(SingaariChatSession)
        .filter(SingaariChatSession.id == session_id, SingaariChatSession.student_id == current_student.id)
        .first()
    )
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found.")
    s.title = sanitize_singaari_text(payload.title, 120) or "Study Chat"
    db.commit()
    return {"id": s.id, "title": s.title}


@router.delete("/sessions/{session_id}")
def delete_chat_session(
    session_id: int,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    s = (
        db.query(SingaariChatSession)
        .filter(SingaariChatSession.id == session_id, SingaariChatSession.student_id == current_student.id)
        .first()
    )
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found.")
    db.delete(s)
    db.commit()
    return {"deleted": True}


@router.post("/sessions/{session_id}/chat")
async def session_chat_stream(
    session_id: int,
    payload: SessionChatReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    s = (
        db.query(SingaariChatSession)
        .filter(SingaariChatSession.id == session_id, SingaariChatSession.student_id == current_student.id)
        .first()
    )
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found.")

    clean_msg = sanitize_singaari_text(payload.message, 1500)
    if not clean_msg:
        raise HTTPException(status_code=400, detail="Please enter a message.")

    gateway = get_llm_gateway()
    try:
        gateway.check_rate_limit(current_student.id)
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))

    settings = _get_or_create_settings(db, current_student.id)
    streak = _get_or_create_streak(db, current_student.id)

    # Auto-title new chats from the first user prompt
    existing_count = len(s.messages)
    if existing_count == 0 or s.title in ("New Study Chat", "Study Chat"):
        s.title = _auto_title(clean_msg)
    s.language = payload.language
    s.updated_at = _utc_now()

    level_note = ""
    if payload.explain_level == "simple":
        level_note = "Explain like to a beginner in very simple everyday words with one tiny analogy."
    elif payload.explain_level == "normal":
        level_note = "Explain clearly at a college student level with one concise example."
    elif payload.explain_level == "interview":
        level_note = "Explain concisely in interview-style, mentioning complexity or edge cases."

    ctx = {
        "first_name": settings.nickname or (current_student.name or "").split(" ")[0],
        "current_page": payload.current_page or "/student/singaari",
        "streak_days": streak.current_streak or 0,
        "attached_code": payload.attached_code,
        "code_language": payload.code_language,
        "last_error": payload.last_error,
    }
    sys_prompt = build_singaari_system_prompt(language=payload.language, context=ctx)
    if level_note:
        sys_prompt += f"\n\nEXPLANATION LEVEL\n- {level_note}"

    llm_msgs = [LLMMessage(role="system", content=sys_prompt)]
    for prev in s.messages[-10:]:
        llm_msgs.append(LLMMessage(role=prev.role, content=sanitize_singaari_text(prev.content, 1500)))
    llm_msgs.append(LLMMessage(role="user", content=clean_msg))

    user_row = SingaariChatMessageRow(session_id=s.id, role="user", content=clean_msg)
    db.add(user_row)
    db.commit()

    llm_req = LLMRequest(messages=llm_msgs, max_tokens=420, temperature=0.6, timeout_seconds=14.0)

    async def _gen():
        parts = []
        used_fallback = False
        try:
            async for chunk in gateway.stream(llm_req):
                safe = sanitize_singaari_text(chunk, 2000)
                if chunk.startswith(" ") and safe and not safe.startswith(" "):
                    safe = " " + safe
                if chunk.endswith(" ") and safe and not safe.endswith(" "):
                    safe = safe + " "
                if safe:
                    parts.append(safe)
                    yield f"data: {json.dumps({'token': safe, 'title': s.title})}\n\n"
        except (AllKeysExhaustedError, LLMProviderError):
            used_fallback = True
            fb = (
                "Ippo konjam yosikka kashtama irukku, aana naan inga dhaan irukken. Konjam neram kazhichu try pannunga."
                if payload.language == "ta"
                else "I'm having a little trouble thinking right now, but I'm still here. Try again in a moment."
            )
            parts = [fb]
            yield f"data: {json.dumps({'token': fb, 'title': s.title})}\n\n"

        final_text = sanitize_singaari_text("".join(parts)) or "Let's try that question again in a moment."
        db.add(SingaariChatMessageRow(session_id=s.id, role="assistant", content=final_text))
        s.updated_at = _utc_now()
        db.commit()
        yield f"data: {json.dumps({'done': True, 'text': final_text, 'title': s.title, 'fallback': used_fallback})}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- 2. Learning Support: Explain Error, Hint Ladder, Code Review, Explain Simply ----

@router.post("/explain-error")
async def explain_error(
    payload: ExplainErrorReq,
    current_student: User = Depends(require_student),
):
    fallback = (
        "Andha error message exact line-ah kaattudhu. Spelling, missing semicolon/bracket, illa column name check pannunga."
        if payload.reply_language == "ta"
        else "That error message points straight to the trouble spot. Check spelling, missing brackets or semicolons, and column or variable names before changing logic."
    )
    prompt = (
        f"Explain this {payload.language.upper()} error in simple friendly words in 2 to 3 short sentences. "
        f"Give a hint before any fix and do NOT dump the full solution. No emojis.\n"
        f"Problem: {payload.problem_title or 'Practice problem'}\n"
        f"Code:\n```{payload.language}\n{payload.code[:2500]}\n```\n"
        f"Error:\n{payload.error_message[:900]}"
    )
    explanation = await _llm_single(prompt, payload.reply_language, max_tokens=260, fallback=fallback)
    return {"explanation": explanation}


@router.post("/code-review")
async def code_review_tip(
    payload: CodeReviewReq,
    current_student: User = Depends(require_student),
):
    fallback = (
        "Super solution. Next step-a variable names clear-a irukka nu paarunga, aprom edge cases check pannunga."
        if payload.reply_language == "ta"
        else "Nice working solution. As one small polish step, double-check variable naming and whether edge cases like empty or NULL inputs stay clean."
    )
    prompt = (
        f"The student just solved this {payload.language.upper()} problem correctly. "
        f"Give exactly ONE friendly, practical improvement tip (about naming, edge cases, or time/space complexity) in 1 to 2 short sentences. No emojis.\n"
        f"Problem: {payload.problem_title or 'Practice problem'}\n"
        f"Code:\n```{payload.language}\n{payload.code[:2500]}\n```"
    )
    tip = await _llm_single(prompt, payload.reply_language, max_tokens=150, fallback=fallback)
    return {"tip": tip}


@router.post("/explain-simply")
async def explain_concept_simply(
    payload: ExplainSimplyReq,
    current_student: User = Depends(require_student),
):
    style_desc = {
        "simple": "very simple beginner words with one tiny everyday analogy",
        "normal": "clear college-level explanation with one short example",
        "interview": "crisp interview-ready explanation highlighting edge cases or complexity",
    }[payload.level]
    fallback = (
        f"{payload.concept} ({payload.level}): Start with a tiny example and trace input to output step by step."
    )
    prompt = (
        f"Explain the concept '{payload.concept}' using {style_desc}. "
        f"Keep it concise (2 to 4 short sentences) and use NO emojis."
    )
    text = await _llm_single(prompt, payload.reply_language, max_tokens=260, fallback=fallback)
    return {"concept": payload.concept, "level": payload.level, "explanation": text}


@router.get("/hints/{bank_item_id}")
def get_hint_ladder_status(
    bank_item_id: int,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    row = (
        db.query(HintLadderProgress)
        .filter(
            HintLadderProgress.student_id == current_student.id,
            HintLadderProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    if not row:
        return {"max_level_unlocked": 0, "solution_viewed": False, "hints": {}}
    return {
        "max_level_unlocked": row.max_level_unlocked or 0,
        "solution_viewed": bool(row.solution_viewed),
        "hints": row.hints_cache or {},
    }


@router.post("/hints/{bank_item_id}/unlock")
async def unlock_next_hint(
    bank_item_id: int,
    payload: HintUnlockReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionBankItem, bank_item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Problem not found.")

    row = (
        db.query(HintLadderProgress)
        .filter(
            HintLadderProgress.student_id == current_student.id,
            HintLadderProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    if not row:
        row = HintLadderProgress(
            student_id=current_student.id,
            bank_item_id=bank_item_id,
            max_level_unlocked=0,
            hints_cache={},
        )
        db.add(row)
        db.flush()

    next_level = min(3, (row.max_level_unlocked or 0) + 1)
    level_key = str(next_level)
    cache = dict(row.hints_cache or {})

    if level_key not in cache:
        is_sql, title, problem_brief = _build_problem_context_for_hint(item)
        lang_rule = (
            "This is a PostgreSQL SQL problem. Give ONLY SQL hints using ONLY the exact table and column names listed above."
            if is_sql
            else "This is a Java coding problem (NOT SQL). Do NOT mention SQL tables, JOIN, GROUP BY, or queries."
        )
        script_rule = (
            "Write Tamil words STRICTLY in English/Latin letters (A-Z) only. Never output Tamil Unicode script."
            if payload.reply_language == "ta"
            else "Write in simple, clear English."
        )
        instruction = {
            1: (
                "Level 1 Nudge: Give ONE short, concrete nudge (1 to 2 sentences) naming the specific idea or pattern "
                "needed for THIS exact problem. Do NOT reveal full code or invent a different problem."
            ),
            2: (
                "Level 2 Stronger Hint: Give a clear 2 to 3 sentence hint explaining the exact data structure/algorithm "
                "(or exact SQL clause/join/filter) for THIS problem. Do NOT write the full answer."
            ),
            3: (
                "Level 3 Step-by-Step Outline: Give a concise 3 to 4 numbered plain-text plan tailored specifically to "
                "THIS problem statement without giving finished code."
            ),
        }[next_level]
        fallback = {
            1: f"Start by checking what each {'column and row filter' if is_sql else 'input constraint and condition'} means in {title}.",
            2: f"Trace one small example for {title} and notice {'which rows need grouping, joining, or filtering' if is_sql else 'how two pointers, counters, or a map can scan the input cleanly'}.",
            3: (
                f"1. Read the schema and output columns required by {title}.\n"
                "2. Filter rows with WHERE before aggregating or ordering.\n"
                "3. Join or group only on the exact keys shown in the schema.\n"
                "4. Double-check ordering, aliases, and NULL handling."
                if is_sql
                else f"1. Read the inputs and expected return value for {title}.\n"
                "2. Handle small or edge-case inputs first.\n"
                "3. Scan the input once while tracking the needed state or counts.\n"
                "4. Return the exact format asked by the method signature."
            ),
        }[next_level]
        hint_text = await _llm_single(
            f"{instruction}\n{lang_rule}\n{script_rule}\nDo NOT prefix with 'Singaari'. No emojis.\n\n{problem_brief}",
            payload.reply_language,
            max_tokens=520,
            fallback=fallback,
            temperature=0.35,
        )
        cache[level_key] = hint_text

    row.max_level_unlocked = next_level
    row.hints_cache = cache
    db.commit()
    return {
        "max_level_unlocked": row.max_level_unlocked,
        "solution_viewed": bool(row.solution_viewed),
        "hints": row.hints_cache,
    }


@router.post("/hints/{bank_item_id}/reveal-solution")
def reveal_solution_after_ladder(
    bank_item_id: int,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionBankItem, bank_item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Problem not found.")
    row = (
        db.query(HintLadderProgress)
        .filter(
            HintLadderProgress.student_id == current_student.id,
            HintLadderProgress.bank_item_id == bank_item_id,
        )
        .first()
    )
    if not row or (row.max_level_unlocked or 0) < 3:
        raise HTTPException(status_code=400, detail="Unlock all three hint levels first before viewing the full solution.")
    row.solution_viewed = True
    db.commit()
    ref_solution = (item.payload or {}).get("reference_solution") or "No reference solution stored for this problem."
    return {"solution_viewed": True, "solution": ref_solution}


# ---- 3. Revision Cards & Spaced Repetition (1, 3, 7 days) ----

@router.get("/revision-cards")
def list_revision_cards(
    date_key: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(SpacedRepetitionItem, RevisionCard)
        .join(RevisionCard, SpacedRepetitionItem.card_id == RevisionCard.id)
        .filter(SpacedRepetitionItem.student_id == current_student.id)
        .order_by(SpacedRepetitionItem.is_mastered.asc(), SpacedRepetitionItem.due_date.asc())
        .all()
    )
    cards = []
    due_count = 0
    quick_revisit_count = 0
    for q, c in rows:
        is_due = (not q.is_mastered) and (q.due_date <= date_key)
        if is_due:
            due_count += 1
        if c.tag == "Quick revisit" and not q.is_mastered:
            quick_revisit_count += 1
        cards.append({
            "queue_id": q.id,
            "card_id": c.id,
            "source_type": c.source_type,
            "topic": c.topic,
            "tag": c.tag,
            "front": sanitize_singaari_text(c.front),
            "back": sanitize_singaari_text(c.back),
            "interval_days": q.interval_days,
            "due_date": q.due_date,
            "review_count": q.review_count,
            "is_mastered": bool(q.is_mastered),
            "is_due": is_due,
        })
    return {
        "due_count": due_count,
        "quick_revisit_count": quick_revisit_count,
        "total_count": len(cards),
        "cards": cards,
    }


@router.post("/revision-cards/generate")
def generate_revision_cards(
    payload: GenerateCardsReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    # Prevent duplicate cards for the same bank_item_id + tag
    if payload.bank_item_id:
        tag = "Review" if payload.outcome == "solved" else "Quick revisit"
        existing = (
            db.query(RevisionCard)
            .filter(
                RevisionCard.student_id == current_student.id,
                RevisionCard.bank_item_id == payload.bank_item_id,
                RevisionCard.tag == tag,
            )
            .first()
        )
        if existing:
            return {"created": 0, "message": "Cards already in your revision queue."}

    label = payload.title or payload.topic or "this problem"
    due = payload.due_date
    created_cards = []

    if payload.outcome == "solved":
        pairs = [
            (
                f"What core pattern helped solve {label} ({payload.topic})?",
                f"Review your winning {payload.source_type.upper()} approach for {label}, especially how you handled the main logic.",
            ),
            (
                f"What edge case should you always check in {payload.topic} problems?",
                "Check empty inputs, single items, duplicates, NULL values, and exact tie-breaking or sorting order.",
            ),
        ]
        tag = "Review"
        interval = 1
    else:
        pairs = [
            (
                f"Quick revisit: {label} ({payload.topic})",
                "Re-read the prompt calmly, trace one small example by hand, and spot the step where your answer diverged.",
            ),
        ]
        tag = "Quick revisit"
        interval = 1

    for front, back in pairs:
        card = RevisionCard(
            student_id=current_student.id,
            source_type=payload.source_type,
            bank_item_id=payload.bank_item_id,
            topic=payload.topic or "General",
            front=sanitize_singaari_text(front),
            back=sanitize_singaari_text(back),
            tag=tag,
        )
        db.add(card)
        db.flush()
        sr = SpacedRepetitionItem(
            student_id=current_student.id,
            card_id=card.id,
            interval_days=interval,
            due_date=due,
        )
        db.add(sr)
        created_cards.append(card.id)

    db.commit()
    return {"created": len(created_cards), "tag": tag}


@router.post("/revision-cards/{queue_id}/review")
def review_revision_card(
    queue_id: int,
    payload: ReviewCardReq,
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    sr = (
        db.query(SpacedRepetitionItem)
        .filter(
            SpacedRepetitionItem.id == queue_id,
            SpacedRepetitionItem.student_id == current_student.id,
        )
        .first()
    )
    if not sr:
        raise HTTPException(status_code=404, detail="Revision card not found.")

    today = date.fromisoformat(payload.today_date)
    sr.review_count = (sr.review_count or 0) + 1
    sr.last_reviewed_at = _utc_now()

    if payload.remembered:
        if sr.interval_days < 3:
            sr.interval_days = 3
            sr.due_date = (today + timedelta(days=3)).isoformat()
        elif sr.interval_days < 7:
            sr.interval_days = 7
            sr.due_date = (today + timedelta(days=7)).isoformat()
        else:
            sr.is_mastered = True
    else:
        sr.interval_days = 1
        sr.due_date = (today + timedelta(days=1)).isoformat()
        sr.is_mastered = False

    db.commit()
    return {
        "queue_id": sr.id,
        "interval_days": sr.interval_days,
        "due_date": sr.due_date,
        "is_mastered": bool(sr.is_mastered),
    }


# ---- 4. Social: Match Recap ----

@router.get("/match-recap/{match_id}")
def get_friendly_match_recap(
    match_id: int,
    reply_language: str = Query("en"),
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    match = db.get(FriendlyMatch, match_id)
    if not match:
        raise HTTPException(status_code=404, detail="Match not found.")

    q_items = {
        q.id: q
        for q in db.query(QuestionBankItem).filter(QuestionBankItem.id.in_(match.question_ids or [])).all()
    }
    players = []
    for p in match.participants:
        if p.invite_status not in ("joined", "left"):
            continue
        solved_set = set(p.solved_question_ids or [])
        missed_topics = []
        for qid in (match.question_ids or []):
            if qid not in solved_set and qid in q_items:
                t = q_items[qid].topic or q_items[qid].subject or "General"
                if t not in missed_topics:
                    missed_topics.append(t)
        user = db.get(User, p.student_id)
        players.append({
            "student_id": p.student_id,
            "name": user.name if user else "Player",
            "medal": p.medal,
            "solved_count": p.solved_count or 0,
            "total_questions": len(match.question_ids or []),
            "missed_topics": missed_topics,
            "suggestion": (
                f"Practise {', '.join(missed_topics[:2])} next for a stronger rematch."
                if missed_topics
                else "Solved everything cleanly. Try raising the difficulty next time."
            ),
        })

    return {
        "match_id": match.id,
        "title": match.title,
        "summary_line": (
            "Match mudinjiduchu. Ovvoru player-oda strong spots and practice topics inga irukku."
            if reply_language == "ta"
            else "Match wrapped up. Here is what each player can practise next for an even sharper rematch."
        ),
        "players": players,
    }


# ---- 5. Wardrobe (Unlockable SVG Outfits & Accessories) ----

@router.get("/wardrobe")
def get_wardrobe(
    current_student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    settings = _get_or_create_settings(db, current_student.id)
    xp_rec = _get_or_create_xp(db, current_student.id)
    streak_rec = _get_or_create_streak(db, current_student.id)
    xp_val = xp_rec.total_xp or 0
    best_streak = max(streak_rec.current_streak or 0, streak_rec.longest_streak or 0)

    outfits = [{**o, "unlocked": _unlocked(o, xp_val, best_streak)} for o in OUTFIT_CATALOG]
    accessories = [{**a, "unlocked": _unlocked(a, xp_val, best_streak)} for a in ACCESSORY_CATALOG]
    return {
        "total_xp": xp_val,
        "best_streak": best_streak,
        "equipped_outfit": settings.equipped_outfit or "classic_hoodie",
        "equipped_accessory": settings.equipped_accessory or "pencil_bun",
        "outfits": outfits,
        "accessories": accessories,
    }


# ---- 6. Study Plans, Reflections, Feedback, Custom Milestones ----

@router.get("/study-plans")
def list_study_plans(current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    rows = db.query(StudyPlan).filter(StudyPlan.student_id == current_student.id).order_by(StudyPlan.created_at.desc()).all()
    return {"plans": [
        {"id": r.id, "title": r.title, "focus_track": r.focus_track, "target_date": r.target_date, "items": r.items or [], "is_active": r.is_active}
        for r in rows
    ]}


@router.post("/study-plans")
def create_study_plan(payload: StudyPlanReq, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    r = StudyPlan(
        student_id=current_student.id,
        title=sanitize_singaari_text(payload.title, 140),
        focus_track=payload.focus_track,
        target_date=payload.target_date,
        items=[sanitize_singaari_text(i, 160) for i in payload.items if str(i).strip()],
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    return {"id": r.id, "title": r.title}


@router.delete("/study-plans/{plan_id}")
def delete_study_plan(plan_id: int, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    r = db.query(StudyPlan).filter(StudyPlan.id == plan_id, StudyPlan.student_id == current_student.id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Study plan not found.")
    db.delete(r)
    db.commit()
    return {"deleted": True}


@router.get("/reflections")
def list_reflections(current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    rows = db.query(Reflection).filter(Reflection.student_id == current_student.id).order_by(Reflection.created_at.desc()).limit(20).all()
    return {"reflections": [
        {
            "id": r.id,
            "date_key": r.date_key,
            "learned_note": sanitize_singaari_text(r.learned_note),
            "stuck_note": sanitize_singaari_text(r.stuck_note),
            "next_step_note": sanitize_singaari_text(r.next_step_note),
        }
        for r in rows
    ]}


@router.post("/reflections")
def add_reflection(payload: ReflectionReq, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    r = Reflection(
        student_id=current_student.id,
        date_key=payload.date_key,
        learned_note=sanitize_singaari_text(payload.learned_note, 600),
        stuck_note=sanitize_singaari_text(payload.stuck_note, 600),
        next_step_note=sanitize_singaari_text(payload.next_step_note, 600),
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    return {"id": r.id}


@router.post("/feedback")
def submit_feedback(payload: FeedbackReq, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    f = SingaariFeedback(
        student_id=current_student.id,
        category=payload.category,
        rating=payload.rating,
        comment=sanitize_singaari_text(payload.comment, 800),
    )
    db.add(f)
    db.commit()
    return {"saved": True}


@router.get("/milestones")
def list_custom_milestones(current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    xp_rec = _get_or_create_xp(db, current_student.id)
    streak_rec = _get_or_create_streak(db, current_student.id)
    solved_coding = db.query(CodingPracticeProgress).filter(
        CodingPracticeProgress.student_id == current_student.id,
        CodingPracticeProgress.status == "solved",
    ).count()
    solved_obj = db.query(ObjectivePracticeProgress).filter(
        ObjectivePracticeProgress.student_id == current_student.id,
        ObjectivePracticeProgress.is_correct.is_(True),
    ).count()
    total_solved = solved_coding + solved_obj

    rows = db.query(CustomMilestone).filter(CustomMilestone.student_id == current_student.id).order_by(CustomMilestone.created_at.desc()).all()
    out = []
    for m in rows:
        curr = total_solved if m.target_metric == "total_solved" else (
            max(streak_rec.current_streak or 0, streak_rec.longest_streak or 0)
            if m.target_metric == "streak"
            else (xp_rec.total_xp or 0)
        )
        if curr >= m.target_value and not m.is_achieved:
            m.is_achieved = True
            m.achieved_at = _utc_now()
        out.append({
            "id": m.id,
            "title": sanitize_singaari_text(m.title, 120),
            "target_metric": m.target_metric,
            "target_value": m.target_value,
            "current_value": curr,
            "is_achieved": bool(m.is_achieved),
        })
    db.commit()
    return {"milestones": out}


@router.post("/milestones")
def create_custom_milestone(payload: MilestoneReq, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    m = CustomMilestone(
        student_id=current_student.id,
        title=sanitize_singaari_text(payload.title, 120),
        target_metric=payload.target_metric,
        target_value=payload.target_value,
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    return {"id": m.id, "title": m.title}


@router.delete("/milestones/{milestone_id}")
def delete_custom_milestone(milestone_id: int, current_student: User = Depends(require_student), db: Session = Depends(get_db)):
    m = db.query(CustomMilestone).filter(CustomMilestone.id == milestone_id, CustomMilestone.student_id == current_student.id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Milestone not found.")
    db.delete(m)
    db.commit()
    return {"deleted": True}
