import random
from typing import Any, Dict, List, Optional, Set, Tuple

ALL_QUESTION_TYPES = {"mcq", "fillup", "match", "true_false", "coding", "sql"}


def _q_type(q: Any) -> str:
    return q["question_type"] if isinstance(q, dict) else q.question_type


def _q_section_id(q: Any) -> str | None:
    return q.get("section_id") if isinstance(q, dict) else getattr(q, "section_id", None)


def _q_key(q: Any, idx: int) -> int:
    if isinstance(q, dict):
        return idx
    q_id = getattr(q, "id", None)
    return q_id if q_id is not None else idx


def _sec_allowed_types(sec: Dict[str, Any]) -> Set[str]:
    raw = sec.get("allowed_types") or []
    cleaned = {str(t).strip() for t in raw if str(t).strip()}
    return cleaned or set(ALL_QUESTION_TYPES)


def validate_sections_capacity(sections: List[Dict[str, Any]], questions: List[Any]) -> List[str]:
    """Validate that pool questions can satisfy every configured section without reuse."""
    if not sections:
        return []

    errors: List[str] = []
    indexed_pool = [(idx, q) for idx, q in enumerate(questions)]

    # Sort allocation order so more constrained (fewer allowed types, explicit limit) go first
    ordered_for_alloc = sorted(
        enumerate(sections),
        key=lambda pair: (
            pair[1].get("questions_to_ask") is None,
            len(_sec_allowed_types(pair[1])),
            pair[0],
        ),
    )

    used_keys: Set[int] = set()
    for _orig_idx, sec in ordered_for_alloc:
        sid = sec.get("id")
        title = sec.get("title") or sid or "Section"
        allowed = _sec_allowed_types(sec)
        req_raw = sec.get("questions_to_ask")
        req = int(req_raw) if req_raw is not None else None

        explicit = [
            (k, q)
            for k, q in indexed_pool
            if k not in used_keys and sid and _q_section_id(q) == sid
        ]
        if explicit:
            candidates = explicit
        else:
            candidates = [
                (k, q)
                for k, q in indexed_pool
                if k not in used_keys
                and _q_type(q) in allowed
                and (_q_section_id(q) is None or _q_section_id(q) == sid)
            ]

        total_type_in_pool = sum(1 for _k, q in indexed_pool if _q_type(q) in allowed)
        if req is not None:
            if total_type_in_pool < req:
                errors.append(
                    f"Section '{title}' requires {req} question(s) ({', '.join(sorted(allowed))}), "
                    f"but only {total_type_in_pool} matching question(s) exist in pool."
                )
            elif len(candidates) < req:
                errors.append(
                    f"Section '{title}' requires {req} unique question(s) ({', '.join(sorted(allowed))}), "
                    f"but only {len(candidates)} remain unused after allocating overlapping sections."
                )
            for k, _q in candidates[:req]:
                used_keys.add(k)
        else:
            for k, _q in candidates:
                used_keys.add(k)

    return errors


def compute_sections_effective_count(sections: List[Dict[str, Any]], questions: List[Any]) -> int:
    if not sections:
        return len(questions)

    indexed_pool = list(enumerate(questions))
    ordered_for_alloc = sorted(
        enumerate(sections),
        key=lambda pair: (
            pair[1].get("questions_to_ask") is None,
            len(_sec_allowed_types(pair[1])),
            pair[0],
        ),
    )
    used_keys: Set[int] = set()
    total = 0
    for _orig_idx, sec in ordered_for_alloc:
        sid = sec.get("id")
        allowed = _sec_allowed_types(sec)
        req_raw = sec.get("questions_to_ask")
        req = int(req_raw) if req_raw is not None else None

        explicit = [
            (k, q)
            for k, q in indexed_pool
            if k not in used_keys and sid and _q_section_id(q) == sid
        ]
        candidates = explicit or [
            (k, q)
            for k, q in indexed_pool
            if k not in used_keys
            and _q_type(q) in allowed
            and (_q_section_id(q) is None or _q_section_id(q) == sid)
        ]
        take = min(req, len(candidates)) if req is not None else len(candidates)
        for k, _q in candidates[:take]:
            used_keys.add(k)
        total += take
    return total


def allocate_section_questions(
    sections: List[Dict[str, Any]],
    pool: List[Any],
    shuffle_within: bool = False,
    multi_attempt_random: bool = False,
    excluded_ids: Optional[Set[int]] = None,
) -> Tuple[List[Any], Dict[str, str]]:
    """
    Randomly draw questions per section based on allowed_types and questions_to_ask
    without duplicating a question across sections or repeating already-mastered questions.
    """
    if not sections:
        eligible = [q for q in pool if not excluded_ids or q.id not in excluded_ids]
        return eligible, {}

    ordered_for_alloc = sorted(
        enumerate(sections),
        key=lambda pair: (
            pair[1].get("questions_to_ask") is None,
            len(_sec_allowed_types(pair[1])),
            pair[0],
        ),
    )

    used_ids: Set[int] = set()
    blocked_ids: Set[int] = set(excluded_ids or ())
    chosen_by_sec_id: Dict[str, List[Any]] = {}

    for _orig_idx, sec in ordered_for_alloc:
        sid = sec.get("id")
        if not sid:
            continue
        allowed = _sec_allowed_types(sec)
        req_raw = sec.get("questions_to_ask")
        req = int(req_raw) if req_raw is not None else None

        explicit = [
            q
            for q in pool
            if q.id not in used_ids and q.id not in blocked_ids and q.section_id == sid
        ]
        if explicit:
            candidates = explicit
        else:
            candidates = [
                q
                for q in pool
                if q.id not in used_ids
                and q.id not in blocked_ids
                and q.question_type in allowed
                and (q.section_id is None or q.section_id == sid)
            ]

        take_count = min(req, len(candidates)) if req is not None else len(candidates)
        if req is not None or shuffle_within or multi_attempt_random:
            picked = random.sample(candidates, take_count)
            if not shuffle_within and req is None and not multi_attempt_random:
                picked.sort(key=lambda item: item.order_index)
        else:
            picked = candidates[:take_count]

        for q in picked:
            used_ids.add(q.id)
        chosen_by_sec_id[sid] = picked

    selected_questions: List[Any] = []
    section_map: Dict[str, str] = {}
    for sec in sections:
        sid = sec.get("id")
        if not sid:
            continue
        for q in chosen_by_sec_id.get(sid, []):
            selected_questions.append(q)
            section_map[str(q.id)] = sid

    return selected_questions, section_map
