from typing import Any, Dict, List, Tuple
import random


def _normalize_text(value: str, case_sensitive: bool = False) -> str:
    cleaned = " ".join(value.strip().split())
    return cleaned if case_sensitive else cleaned.lower()


def build_student_question_view(
    question,
    shuffled_right: List[str] | None = None,
    section_id_override: str | None = None,
    include_instant_key: bool = False,
) -> Dict[str, Any]:
    """Return a sanitized question dictionary without leaking correct answers."""
    q_type = question.question_type
    payload = question.payload or {}
    view_payload: Dict[str, Any] = {}
    instant_key: Any = None

    if q_type == "mcq":
        view_payload = {
            "options": payload.get("options", []),
        }
        if include_instant_key:
            instant_key = {
                "correct_option_index": payload.get("correct_option_index"),
                "explanation": str(payload.get("explanation") or "").strip() or None,
            }
    elif q_type == "fillup":
        view_payload = {
            "case_sensitive": bool(payload.get("case_sensitive", False)),
        }
        if include_instant_key:
            instant_key = {
                "accepted_answers": payload.get("accepted_answers", []),
                "case_sensitive": bool(payload.get("case_sensitive", False)),
                "explanation": str(payload.get("explanation") or "").strip() or None,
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
        if include_instant_key:
            instant_key = {
                "pairs": {str(idx): pair.get("right") for idx, pair in enumerate(pairs)},
                "explanation": str(payload.get("explanation") or "").strip() or None,
            }
    elif q_type == "true_false":
        view_payload = {}
        if include_instant_key:
            instant_key = {
                "correct_answer": bool(payload.get("correct_answer")),
                "explanation": str(payload.get("explanation") or "").strip() or None,
            }
    elif q_type == "coding":
        raw_inputs = payload.get("input_testcases", [])
        sanitized_tests = [
            {
                "label": tc.get("label") or f"Test Case {idx + 1}",
                "input": tc.get("input") or {},
                "expected": tc.get("expected"),
                "is_sample": bool(tc.get("is_sample", idx < 2)),
            }
            for idx, tc in enumerate(raw_inputs)
        ]
        view_payload = {
            "title": payload.get("title") or question.prompt,
            "description": payload.get("description") or question.prompt,
            "topic": payload.get("topic") or "Java Coding",
            "difficulty": payload.get("difficulty") or "Medium",
            "hint": payload.get("hint") or "",
            "constraints": payload.get("constraints") or [],
            "example_testcases": payload.get("example_testcases") or [],
            "method_definition": payload.get("method_definition") or {},
            "test_cases": sanitized_tests,
            "reference_solution": payload.get("solution") or "",
        }
    elif q_type == "sql":
        raw_inputs = payload.get("input_testcases", [])
        sanitized_tests = [
            {
                "label": tc.get("label") or f"Dataset {idx + 1}",
                "seed_sql": tc.get("seed_sql") or tc.get("seedSql") or "",
                "use_predefined_seed": bool(tc.get("use_predefined_seed", False)),
                "schema_sql": tc.get("schema_sql") or tc.get("schemaSql") or "",
                "order_sensitive": tc.get("order_sensitive"),
                "expected": tc.get("expected"),
                "is_sample": bool(tc.get("is_sample", idx < 2)),
            }
            for idx, tc in enumerate(raw_inputs)
        ]
        view_payload = {
            "title": payload.get("title") or question.prompt,
            "description": payload.get("description") or question.prompt,
            "topic": payload.get("topic") or "SQL",
            "difficulty": payload.get("difficulty") or "Medium",
            "hint": payload.get("hint") or "",
            "constraints": payload.get("constraints") or [],
            "example_testcases": payload.get("example_testcases") or [],
            "database_key": payload.get("database_key") or "",
            "database_name": payload.get("database_name") or "",
            "schema_sql": payload.get("schema_sql") or "",
            "dialect": payload.get("dialect") or "postgresql",
            "order_sensitive": bool(payload.get("order_sensitive", False)),
            "verification_query": payload.get("verification_query") or "",
            "starter_code": payload.get("starter_code") or "-- Write your PostgreSQL query below\n",
            "test_cases": sanitized_tests,
            "reference_solution": payload.get("solution") or "",
        }

    result: Dict[str, Any] = {
        "id": question.id,
        "order_index": getattr(question, "order_index", 0),
        "section_id": section_id_override if section_id_override is not None else getattr(question, "section_id", None),
        "question_type": q_type,
        "prompt": question.prompt,
        "marks": question.marks,
        "payload": view_payload,
    }
    if include_instant_key and instant_key is not None:
        result["instant_key"] = instant_key
    return result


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

    elif q_type in {"coding", "sql"}:
        input_testcases = payload.get("input_testcases", [])
        total_cases = len(input_testcases)
        correct_answer_display = payload.get("solution", "")
        if isinstance(student_answer, dict):
            code = str(student_answer.get("code") or "")
            raw_results = student_answer.get("test_results")
            if code.strip() and total_cases > 0:
                if isinstance(raw_results, list) and len(raw_results) == total_cases:
                    passed_count = sum(1 for r in raw_results if isinstance(r, dict) and r.get("passed") is True)
                else:
                    try:
                        passed_count = int(student_answer.get("passed_count") or 0)
                    except (TypeError, ValueError):
                        passed_count = 0
                passed_count = max(0, min(passed_count, total_cases))
                earned_marks = round((passed_count / total_cases) * max_marks, 2)
                is_correct = passed_count == total_cases
                student_answer_display = {
                    "code": code,
                    "passed_count": passed_count,
                    "total_count": total_cases,
                    "overall_status": student_answer.get("overall_status") or ("ACCEPTED" if is_correct else "ATTEMPTED"),
                }
            elif code.strip():
                student_answer_display = {
                    "code": code,
                    "passed_count": 0,
                    "total_count": total_cases,
                    "overall_status": student_answer.get("overall_status") or "NOT_RUN",
                }
            else:
                student_answer_display = None
        else:
            student_answer_display = None

    explanation = str(payload.get("explanation") or "").strip() or None

    return {
        "question_id": question.id,
        "question_type": q_type,
        "prompt": question.prompt,
        "max_marks": max_marks,
        "earned_marks": earned_marks,
        "is_correct": is_correct,
        "student_answer": student_answer_display,
        "correct_answer": correct_answer_display,
        "explanation": explanation,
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
