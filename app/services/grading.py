from typing import Any, Dict, List, Tuple
import random


def _normalize_text(value: str, case_sensitive: bool = False) -> str:
    cleaned = " ".join(value.strip().split())
    return cleaned if case_sensitive else cleaned.lower()


def build_student_question_view(question, shuffled_right: List[str] | None = None) -> Dict[str, Any]:
    """Return a sanitized question dictionary without leaking correct answers."""
    q_type = question.question_type
    payload = question.payload or {}
    view_payload: Dict[str, Any] = {}

    if q_type == "mcq":
        view_payload = {
            "options": payload.get("options", []),
        }
    elif q_type == "fillup":
        view_payload = {
            "case_sensitive": bool(payload.get("case_sensitive", False)),
        }
    elif q_type == "match":
        pairs = payload.get("pairs", [])
        left_items = [{"index": idx, "text": pair["left"]} for idx, pair in enumerate(pairs)]
        if shuffled_right is None:
            right_options = [pair["right"] for pair in pairs]
            random.shuffle(right_options)
        else:
            right_options = shuffled_right
        view_payload = {
            "left_items": left_items,
            "right_options": right_options,
        }
    elif q_type == "true_false":
        view_payload = {}

    return {
        "id": question.id,
        "order_index": question.order_index,
        "question_type": q_type,
        "prompt": question.prompt,
        "marks": question.marks,
        "payload": view_payload,
    }


def grade_question(question, student_answer: Any) -> Dict[str, Any]:
    """Deterministically grade a single question against a student answer."""
    q_type = question.question_type
    payload = question.payload or {}
    max_marks = float(question.marks)
    earned_marks = 0.0
    is_correct = False
    correct_answer_display: Any = None
    student_answer_display: Any = student_answer

    if q_type == "mcq":
        options = payload.get("options", [])
        correct_idx = payload.get("correct_option_index")
        correct_answer_display = options[correct_idx] if isinstance(correct_idx, int) and 0 <= correct_idx < len(options) else None
        selected_idx = student_answer.get("selected_index") if isinstance(student_answer, dict) else None
        if isinstance(selected_idx, int) and 0 <= selected_idx < len(options):
            student_answer_display = options[selected_idx]
            if selected_idx == correct_idx:
                earned_marks = max_marks
                is_correct = True
        else:
            student_answer_display = None

    elif q_type == "fillup":
        accepted = payload.get("accepted_answers", [])
        case_sensitive = bool(payload.get("case_sensitive", False))
        correct_answer_display = accepted
        raw_text = student_answer.get("text") if isinstance(student_answer, dict) else None
        if isinstance(raw_text, str) and raw_text.strip():
            student_answer_display = raw_text.strip()
            norm_student = _normalize_text(raw_text, case_sensitive=case_sensitive)
            norm_accepted = {_normalize_text(ans, case_sensitive=case_sensitive) for ans in accepted if isinstance(ans, str)}
            if norm_student in norm_accepted:
                earned_marks = max_marks
                is_correct = True
        else:
            student_answer_display = None

    elif q_type == "match":
        pairs = payload.get("pairs", [])
        correct_answer_display = pairs
        matches = student_answer.get("matches") if isinstance(student_answer, dict) else None
        if isinstance(matches, dict) and pairs:
            correct_pairs = 0
            readable_matches = []
            for idx, pair in enumerate(pairs):
                chosen_right = matches.get(str(idx))
                readable_matches.append({
                    "left": pair["left"],
                    "chosen_right": chosen_right,
                    "expected_right": pair["right"],
                    "correct": chosen_right == pair["right"],
                })
                if chosen_right == pair["right"]:
                    correct_pairs += 1
            student_answer_display = readable_matches
            earned_marks = round((correct_pairs / len(pairs)) * max_marks, 2)
            is_correct = correct_pairs == len(pairs)
        else:
            student_answer_display = None

    elif q_type == "true_false":
        expected = bool(payload.get("correct_answer"))
        correct_answer_display = expected
        ans = student_answer.get("answer") if isinstance(student_answer, dict) else None
        if isinstance(ans, bool):
            student_answer_display = ans
            if ans is expected:
                earned_marks = max_marks
                is_correct = True
        else:
            student_answer_display = None

    return {
        "question_id": question.id,
        "question_type": q_type,
        "prompt": question.prompt,
        "max_marks": max_marks,
        "earned_marks": earned_marks,
        "is_correct": is_correct,
        "student_answer": student_answer_display,
        "correct_answer": correct_answer_display,
    }


def grade_attempt(questions: List[Any], answers: Dict[str, Any], passing_percentage: float) -> Tuple[float, float, float, bool, List[Dict[str, Any]]]:
    total_score = 0.0
    max_score = 0.0
    details: List[Dict[str, Any]] = []

    for q in sorted(questions, key=lambda item: item.order_index):
        ans = answers.get(str(q.id))
        result = grade_question(q, ans)
        total_score += result["earned_marks"]
        max_score += result["max_marks"]
        details.append(result)

    total_score = round(total_score, 2)
    max_score = round(max_score, 2)
    percentage = round((total_score / max_score) * 100, 2) if max_score > 0 else 0.0
    passed = percentage >= passing_percentage
    return total_score, max_score, percentage, passed, details
