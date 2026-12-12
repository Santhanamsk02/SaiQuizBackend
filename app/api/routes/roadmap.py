from collections import defaultdict
from datetime import datetime, timezone
import re
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import require_admin, require_student
from app.api.routes.student import _extract_practice_meta
from app.db.session import get_db
from app.models.entities import CodingPracticeProgress, QuestionBankItem, Roadmap, User
from app.schemas.roadmap import (
    RoadmapEdgeSchema,
    RoadmapNodeOut,
    RoadmapOut,
    RoadmapQuestionSummaryOut,
    RoadmapUpdateRequest,
)

router = APIRouter(tags=["Roadmaps"])

VALID_TRACKS = {"coding", "sql"}

DEFAULT_META = {
    "coding": {
        "title": "DSA & Java Coding Roadmap",
        "description": "Step-by-step visual learning path covering data structures, algorithms, and Java problem solving.",
    },
    "sql": {
        "title": "PostgreSQL & SQL Mastery Roadmap",
        "description": "Structured SQL query mastery path progressing from SELECT basics to JOINs, CTEs, and Window Functions.",
    },
}


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_track(track: str) -> str:
    clean = str(track or "").strip().lower()
    if clean not in VALID_TRACKS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid roadmap track. Expected 'coding' or 'sql'.",
        )
    return clean


def _get_or_init_roadmap(db: Session, track: str, creator_id: Optional[int] = None) -> Roadmap:
    rm = db.query(Roadmap).filter(Roadmap.track == track).first()
    if rm:
        return rm
    defaults = DEFAULT_META[track]
    rm = Roadmap(
        track=track,
        title=defaults["title"],
        description=defaults["description"],
        is_published=True,
        nodes=[],
        edges=[],
        updated_by_id=creator_id,
    )
    db.add(rm)
    db.commit()
    db.refresh(rm)
    return rm


def _hydrate_roadmap(
    db: Session,
    roadmap: Roadmap,
    *,
    student_id: Optional[int] = None,
    hide_unpublished_for_student: bool = False,
) -> RoadmapOut:
    if hide_unpublished_for_student and not roadmap.is_published:
        return RoadmapOut(
            id=roadmap.id,
            track=roadmap.track,
            title=roadmap.title,
            description=roadmap.description or "",
            is_published=False,
            nodes=[],
            edges=[],
            total_topics=0,
            total_questions=0,
            total_solved=0,
            updated_at=_ensure_utc(roadmap.updated_at),
        )

    raw_nodes = list(roadmap.nodes or [])
    raw_edges = list(roadmap.edges or [])

    # Collect all referenced bank item IDs across nodes
    all_qids: List[int] = []
    seen_qids = set()
    for n in raw_nodes:
        for qid in n.get("question_ids") or []:
            try:
                iq = int(qid)
            except (TypeError, ValueError):
                continue
            if iq not in seen_qids:
                seen_qids.add(iq)
                all_qids.append(iq)

    items_by_id: Dict[int, QuestionBankItem] = {}
    if all_qids:
        items = (
            db.query(QuestionBankItem)
            .filter(
                QuestionBankItem.id.in_(all_qids),
                QuestionBankItem.question_type == roadmap.track,
            )
            .all()
        )
        items_by_id = {it.id: it for it in items}

    prog_by_item: Dict[int, CodingPracticeProgress] = {}
    if student_id and all_qids:
        progs = (
            db.query(CodingPracticeProgress)
            .filter(
                CodingPracticeProgress.student_id == student_id,
                CodingPracticeProgress.bank_item_id.in_(all_qids),
            )
            .all()
        )
        prog_by_item = {p.bank_item_id: p for p in progs}

    nodes_out: List[RoadmapNodeOut] = []
    valid_node_ids = set()
    unique_total_qids = set()
    unique_solved_qids = set()

    sorted_raw = sorted(
        enumerate(raw_nodes),
        key=lambda pair: (int(pair[1].get("order_index", pair[0])), pair[0]),
    )

    for seq_idx, (_, n) in enumerate(sorted_raw):
        nid = str(n.get("id") or f"node_{seq_idx + 1}")
        valid_node_ids.add(nid)
        q_outs: List[RoadmapQuestionSummaryOut] = []
        filtered_qids: List[int] = []
        local_seen = set()
        node_solved = 0

        for raw_qid in n.get("question_ids") or []:
            try:
                iq = int(raw_qid)
            except (TypeError, ValueError):
                continue
            if iq in local_seen or iq not in items_by_id:
                continue
            local_seen.add(iq)
            filtered_qids.append(iq)
            item = items_by_id[iq]
            title, t_name, _, diff, rec_mins, tc_count, _ = _extract_practice_meta(item)
            payload = item.payload or {}
            db_k = str(payload.get("database_key") or "").strip().lower()
            db_n = str(payload.get("database_name") or "").strip()
            prog = prog_by_item.get(iq)
            st = prog.status if prog else "unanswered"

            unique_total_qids.add(iq)
            if st == "solved":
                node_solved += 1
                unique_solved_qids.add(iq)

            q_outs.append(
                RoadmapQuestionSummaryOut(
                    id=item.id,
                    question_type=item.question_type,
                    title=title,
                    topic=t_name,
                    difficulty=diff,
                    recommended_minutes=rec_mins,
                    marks=float(item.marks),
                    database_key=db_k,
                    database_name=db_n,
                    status=st,
                    best_passed_count=(prog.best_passed_count or 0) if prog else 0,
                    total_count=(prog.total_count or tc_count) if prog else tc_count,
                    is_practice=bool(item.is_practice),
                )
            )

        nodes_out.append(
            RoadmapNodeOut(
                id=nid,
                title=str(n.get("title") or "Untitled Topic"),
                description=str(n.get("description") or ""),
                x=float(n.get("x", 0.0)),
                y=float(n.get("y", 0.0)),
                order_index=seq_idx,
                question_ids=filtered_qids,
                questions=q_outs,
                solved_count=node_solved,
                total_count=len(q_outs),
            )
        )

    edges_out: List[RoadmapEdgeSchema] = []
    seen_pairs = set()
    for e_idx, e in enumerate(raw_edges):
        src = str(e.get("source") or "")
        tgt = str(e.get("target") or "")
        if not src or not tgt or src == tgt:
            continue
        if src not in valid_node_ids or tgt not in valid_node_ids:
            continue
        if (src, tgt) in seen_pairs:
            continue
        seen_pairs.add((src, tgt))
        edges_out.append(
            RoadmapEdgeSchema(
                id=str(e.get("id") or f"edge_{e_idx + 1}"),
                source=src,
                target=tgt,
            )
        )

    return RoadmapOut(
        id=roadmap.id,
        track=roadmap.track,
        title=roadmap.title,
        description=roadmap.description or "",
        is_published=bool(roadmap.is_published),
        nodes=nodes_out,
        edges=edges_out,
        total_topics=len(nodes_out),
        total_questions=len(unique_total_qids),
        total_solved=len(unique_solved_qids),
        updated_at=_ensure_utc(roadmap.updated_at),
    )


@router.get("/admin/roadmaps/{track}", response_model=RoadmapOut)
def admin_get_roadmap(
    track: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    clean_track = _validate_track(track)
    rm = _get_or_init_roadmap(db, clean_track, creator_id=admin.id)
    return _hydrate_roadmap(db, rm)


@router.put("/admin/roadmaps/{track}", response_model=RoadmapOut)
def admin_save_roadmap(
    track: str,
    payload: RoadmapUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    clean_track = _validate_track(track)
    rm = _get_or_init_roadmap(db, clean_track, creator_id=admin.id)

    node_ids = set()
    requested_qids = set()
    for n in payload.nodes:
        nid = n.id.strip()
        if not nid:
            raise HTTPException(status_code=400, detail="Every roadmap topic node must have an ID.")
        if nid in node_ids:
            raise HTTPException(status_code=400, detail=f"Duplicate topic node ID: {nid}")
        node_ids.add(nid)
        for qid in n.question_ids:
            requested_qids.add(int(qid))

    valid_qids = set()
    if requested_qids:
        rows = (
            db.query(QuestionBankItem.id)
            .filter(
                QuestionBankItem.id.in_(list(requested_qids)),
                QuestionBankItem.question_type == clean_track,
            )
            .all()
        )
        valid_qids = {r[0] for r in rows}

    ordered_nodes = sorted(
        enumerate(payload.nodes),
        key=lambda pair: (pair[1].order_index, pair[0]),
    )
    clean_nodes = []
    for idx, (_, n) in enumerate(ordered_nodes):
        qids_clean = []
        seen_local = set()
        for qid in n.question_ids:
            iq = int(qid)
            if iq in valid_qids and iq not in seen_local:
                seen_local.add(iq)
                qids_clean.append(iq)
        clean_nodes.append(
            {
                "id": n.id.strip(),
                "title": n.title.strip(),
                "description": n.description.strip(),
                "x": round(float(n.x), 2),
                "y": round(float(n.y), 2),
                "order_index": idx,
                "question_ids": qids_clean,
            }
        )

    clean_edges = []
    seen_pairs = set()
    for idx, e in enumerate(payload.edges):
        src = e.source.strip()
        tgt = e.target.strip()
        if not src or not tgt or src == tgt:
            continue
        if src not in node_ids or tgt not in node_ids:
            continue
        if (src, tgt) in seen_pairs:
            continue
        seen_pairs.add((src, tgt))
        clean_edges.append(
            {
                "id": e.id.strip() or f"edge_{idx + 1}",
                "source": src,
                "target": tgt,
            }
        )

    rm.title = payload.title.strip()
    rm.description = payload.description.strip()
    rm.is_published = bool(payload.is_published)
    rm.nodes = clean_nodes
    rm.edges = clean_edges
    rm.updated_by_id = admin.id
    rm.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(rm)
    return _hydrate_roadmap(db, rm)


@router.post("/admin/roadmaps/{track}/seed-topics", response_model=RoadmapOut)
def admin_seed_roadmap_from_bank(
    track: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Build a neat branched starter roadmap grouped by Question Bank topics & ordered Easy->Medium->Hard."""
    clean_track = _validate_track(track)
    rm = _get_or_init_roadmap(db, clean_track, creator_id=admin.id)

    bank_items = (
        db.query(QuestionBankItem)
        .filter(QuestionBankItem.question_type == clean_track)
        .order_by(QuestionBankItem.id.asc())
        .all()
    )
    if not bank_items:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No {clean_track.upper()} questions found in Question Bank to build a starter roadmap.",
        )

    diff_rank = {"Easy": 0, "Medium": 1, "Hard": 2}
    grouped: Dict[str, List[tuple]] = defaultdict(list)
    for item in bank_items:
        title, t_name, _, diff, _, _, _ = _extract_practice_meta(item)
        grouped[t_name].append((diff_rank.get(diff, 1), item.id, title))

    # Order topics roughly from foundational -> advanced
    if clean_track == "coding":
        priority = ["arrays", "number", "string", "two pointer", "stack", "queue", "binary", "sliding", "linked", "tree", "graph", "dynamic"]
    else:
        priority = ["select", "where", "filter", "aggregate", "group", "join", "subquer", "cte", "window"]

    def _topic_sort_key(topic_name: str):
        low = topic_name.lower()
        for idx, kw in enumerate(priority):
            if kw in low:
                return (idx, low)
        return (len(priority), low)

    sorted_topics = sorted(grouped.keys(), key=_topic_sort_key)

    # Arrange as a visual balanced tree (level 0: 1 node, level 1: up to 2 nodes, level 2+: up to 3 per level)
    levels: List[List[str]] = []
    idx = 0
    if idx < len(sorted_topics):
        levels.append([sorted_topics[idx]])
        idx += 1
    if idx < len(sorted_topics):
        levels.append(sorted_topics[idx : idx + 2])
        idx += 2
    while idx < len(sorted_topics):
        levels.append(sorted_topics[idx : idx + 3])
        idx += 3

    nodes_out = []
    edges_out = []
    node_id_by_topic: Dict[str, str] = {}
    center_x = 460
    x_step = 260
    y_step = 155
    order_counter = 0

    for lvl_idx, row_topics in enumerate(levels):
        count = len(row_topics)
        start_x = center_x - ((count - 1) * x_step) / 2
        y = 50 + lvl_idx * y_step
        for col_idx, t_name in enumerate(row_topics):
            slug = re.sub(r"[^a-z0-9]+", "_", t_name.lower()).strip("_") or f"topic_{order_counter}"
            nid = f"node_{slug}_{order_counter}"
            node_id_by_topic[t_name] = nid
            q_tuples = sorted(grouped[t_name], key=lambda x: (x[0], x[1]))
            nodes_out.append(
                {
                    "id": nid,
                    "title": t_name,
                    "description": f"{len(q_tuples)} {clean_track.upper()} practice problem{'s' if len(q_tuples) != 1 else ''}",
                    "x": round(start_x + col_idx * x_step, 1),
                    "y": round(y, 1),
                    "order_index": order_counter,
                    "question_ids": [qt[1] for qt in q_tuples],
                }
            )
            order_counter += 1

    # Wire clean parent -> child branches between adjacent levels
    for lvl_idx in range(len(levels) - 1):
        parents = levels[lvl_idx]
        children = levels[lvl_idx + 1]
        for c_i, c_topic in enumerate(children):
            p_topic = parents[min(c_i, len(parents) - 1)]
            src = node_id_by_topic[p_topic]
            tgt = node_id_by_topic[c_topic]
            edges_out.append(
                {
                    "id": f"edge_{src}_{tgt}",
                    "source": src,
                    "target": tgt,
                }
            )

    rm.nodes = nodes_out
    rm.edges = edges_out
    rm.updated_by_id = admin.id
    rm.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(rm)
    return _hydrate_roadmap(db, rm)


@router.get("/student/roadmaps/{track}", response_model=RoadmapOut)
def student_get_roadmap(
    track: str,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    clean_track = _validate_track(track)
    rm = db.query(Roadmap).filter(Roadmap.track == clean_track).first()
    if not rm:
        defaults = DEFAULT_META[clean_track]
        return RoadmapOut(
            id=0,
            track=clean_track,
            title=defaults["title"],
            description=defaults["description"],
            is_published=False,
            nodes=[],
            edges=[],
            total_topics=0,
            total_questions=0,
            total_solved=0,
            updated_at=None,
        )
    return _hydrate_roadmap(
        db,
        rm,
        student_id=student.id,
        hide_unpublished_for_student=True,
    )
