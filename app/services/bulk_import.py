import csv
import io
import re
from typing import Any, Dict, List, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

TEMPLATE_HEADERS = [
    "subject",
    "topic",
    "question_type",
    "prompt",
    "marks",
    "option_a",
    "option_b",
    "option_c",
    "option_d",
    "option_e",
    "option_f",
    "correct_answer",
    "case_sensitive",
    "match_pairs",
]

SAMPLE_ROWS = [
    [
        "Computer Science",
        "Data Structures",
        "mcq",
        "Which data structure operates in FIFO order?",
        2,
        "Stack",
        "Queue",
        "Binary Tree",
        "Graph",
        "",
        "",
        "B",
        "false",
        "",
    ],
    [
        "Computer Science",
        "Networking",
        "fillup",
        "HTTP stands for HyperText ___ Protocol.",
        2,
        "",
        "",
        "",
        "",
        "",
        "",
        "Transfer|transfer",
        "false",
        "",
    ],
    [
        "Computer Science",
        "Networking",
        "match",
        "Match each network protocol to its default TCP port.",
        4,
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "false",
        "HTTP=80 | HTTPS=443 | SSH=22",
    ],
    [
        "Computer Science",
        "Operating Systems",
        "true_false",
        "A deadlock requires mutual exclusion, hold and wait, no preemption, and circular wait.",
        1,
        "",
        "",
        "",
        "",
        "",
        "",
        "True",
        "false",
        "",
    ],
]

TYPE_ALIASES = {
    "mcq": "mcq",
    "multiple_choice": "mcq",
    "multiple choice": "mcq",
    "fillup": "fillup",
    "fill_up": "fillup",
    "fill up": "fillup",
    "fill_in_the_blank": "fillup",
    "fill in the blank": "fillup",
    "fill": "fillup",
    "match": "match",
    "matching": "match",
    "match_the_following": "match",
    "match the following": "match",
    "true_false": "true_false",
    "true/false": "true_false",
    "true or false": "true_false",
    "tf": "true_false",
    "boolean": "true_false",
}


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _parse_bool(val: str, default: bool | None = None) -> bool | None:
    norm = val.strip().lower()
    if norm in {"true", "t", "yes", "y", "1"}:
        return True
    if norm in {"false", "f", "no", "n", "0"}:
        return False
    return default


def _parse_match_pairs(raw: str) -> List[Dict[str, str]]:
    if not raw.strip():
        return []
    # Split pairs by pipe, semicolon, or newline
    segments = [seg.strip() for seg in re.split(r"[|;\n]+", raw) if seg.strip()]
    pairs: List[Dict[str, str]] = []
    for seg in segments:
        if "::" in seg:
            left, right = seg.split("::", 1)
        elif "->" in seg:
            left, right = seg.split("->", 1)
        elif "=" in seg:
            left, right = seg.split("=", 1)
        elif ":" in seg:
            left, right = seg.split(":", 1)
        else:
            raise ValueError(f"Invalid match pair '{seg}'. Use 'Left=Right' separated by '|'.")
        left_c, right_c = left.strip(), right.strip()
        if not left_c or not right_c:
            raise ValueError(f"Match pair '{seg}' cannot have an empty side.")
        pairs.append({"left": left_c, "right": right_c})
    return pairs


def _parse_row_dict(
    row: Dict[str, Any],
    row_num: int,
    default_subject: str,
    default_topic: str,
) -> Dict[str, Any]:
    norm_row = {str(k).strip().lower().replace(" ", "_"): _clean_cell(v) for k, v in row.items() if k is not None}

    raw_type = norm_row.get("question_type") or norm_row.get("type") or ""
    q_type = TYPE_ALIASES.get(raw_type.strip().lower())
    if not q_type:
        raise ValueError(
            f"Row {row_num}: invalid question_type '{raw_type}'. Expected mcq, fillup, match, or true_false."
        )

    prompt = norm_row.get("prompt") or norm_row.get("question") or ""
    if not prompt:
        raise ValueError(f"Row {row_num}: prompt is required.")

    raw_marks = norm_row.get("marks", "")
    try:
        marks = float(raw_marks) if raw_marks else 1.0
    except ValueError as exc:
        raise ValueError(f"Row {row_num}: invalid marks '{raw_marks}'.") from exc
    if marks <= 0 or marks > 100:
        raise ValueError(f"Row {row_num}: marks must be between 0 and 100.")

    subject = norm_row.get("subject") or default_subject or "General"
    topic = norm_row.get("topic") or default_topic or "General"

    payload: Dict[str, Any]
    if q_type == "mcq":
        if norm_row.get("options"):
            options = [opt.strip() for opt in re.split(r"[|;]+", norm_row["options"]) if opt.strip()]
        else:
            options = [
                norm_row.get(col, "")
                for col in ["option_a", "option_b", "option_c", "option_d", "option_e", "option_f"]
                if norm_row.get(col, "")
            ]
        if not (2 <= len(options) <= 6):
            raise ValueError(f"Row {row_num}: MCQ requires 2 to 6 options.")

        ans_raw = norm_row.get("correct_answer", "")
        if not ans_raw:
            raise ValueError(f"Row {row_num}: correct_answer is required for MCQ.")

        ans_upper = ans_raw.strip().upper()
        letter_map = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "F": 5}
        correct_idx = None
        if ans_upper in letter_map and letter_map[ans_upper] < len(options):
            correct_idx = letter_map[ans_upper]
        elif ans_raw.isdigit() and 1 <= int(ans_raw) <= len(options):
            correct_idx = int(ans_raw) - 1
        else:
            for idx, opt in enumerate(options):
                if opt.strip().lower() == ans_raw.strip().lower():
                    correct_idx = idx
                    break
        if correct_idx is None:
            raise ValueError(
                f"Row {row_num}: correct_answer '{ans_raw}' does not match A-F, 1-{len(options)}, or any option text."
            )
        payload = {"options": options, "correct_option_index": correct_idx}

    elif q_type == "fillup":
        ans_raw = norm_row.get("correct_answer", "")
        accepted = [a.strip() for a in re.split(r"[|;]+", ans_raw) if a.strip()]
        if not accepted:
            raise ValueError(f"Row {row_num}: correct_answer is required for Fillup.")
        case_sensitive = _parse_bool(norm_row.get("case_sensitive", "false"), default=False)
        payload = {
            "accepted_answers": accepted,
            "case_sensitive": bool(case_sensitive),
        }

    elif q_type == "match":
        pairs_raw = norm_row.get("match_pairs") or norm_row.get("pairs") or norm_row.get("correct_answer") or ""
        try:
            pairs = _parse_match_pairs(pairs_raw)
        except ValueError as exc:
            raise ValueError(f"Row {row_num}: {exc}") from exc
        if not (2 <= len(pairs) <= 8):
            raise ValueError(f"Row {row_num}: Match requires 2 to 8 pairs (e.g. 'HTTP=80 | HTTPS=443').")
        payload = {"pairs": pairs}

    else:  # true_false
        ans_raw = norm_row.get("correct_answer", "")
        parsed = _parse_bool(ans_raw, default=None)
        if parsed is None:
            raise ValueError(f"Row {row_num}: True/False correct_answer must be True or False (got '{ans_raw}').")
        payload = {"correct_answer": parsed}

    return {
        "subject": subject.strip(),
        "topic": topic.strip(),
        "question_type": q_type,
        "prompt": prompt.strip(),
        "marks": marks,
        "payload": payload,
    }


def parse_questions_file(
    content: bytes,
    filename: str,
    default_subject: str = "General",
    default_topic: str = "General",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse an uploaded .csv or .xlsx file into validated question dicts + error strings."""
    lower_name = (filename or "").lower()
    rows_with_nums: List[Tuple[int, Dict[str, Any]]] = []

    if lower_name.endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return [], ["CSV file appears to be empty or missing a header row."]
        for idx, row in enumerate(reader, start=2):
            if not any(_clean_cell(v) for v in row.values()):
                continue
            rows_with_nums.append((idx, row))

    elif lower_name.endswith(".xlsx") or lower_name.endswith(".xlsm"):
        wb = load_workbook(filename=io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if not all_rows:
            return [], ["Excel sheet is empty."]
        headers = [_clean_cell(h) for h in all_rows[0]]
        if not any(headers):
            return [], ["Excel sheet is missing header names in row 1."]
        for idx, raw_vals in enumerate(all_rows[1:], start=2):
            if not any(_clean_cell(v) for v in raw_vals):
                continue
            row_dict = {
                headers[col_i]: raw_vals[col_i] if col_i < len(raw_vals) else ""
                for col_i in range(len(headers))
                if headers[col_i]
            }
            rows_with_nums.append((idx, row_dict))
    else:
        return [], ["Unsupported file format. Please upload a .csv or .xlsx file."]

    if not rows_with_nums:
        return [], ["No question rows found in the uploaded file."]

    parsed: List[Dict[str, Any]] = []
    errors: List[str] = []
    for row_num, row_dict in rows_with_nums:
        try:
            parsed.append(_parse_row_dict(row_dict, row_num, default_subject, default_topic))
        except ValueError as exc:
            errors.append(str(exc))

    return parsed, errors


def build_sample_csv_bytes() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TEMPLATE_HEADERS)
    for row in SAMPLE_ROWS:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def build_sample_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Questions"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="3730A3", end_color="3730A3", fill_type="solid")

    ws.append(TEMPLATE_HEADERS)
    for col_idx in range(1, len(TEMPLATE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill

    for row in SAMPLE_ROWS:
        ws.append(row)

    # Set comfortable column widths
    widths = {
        "A": 20, "B": 20, "C": 15, "D": 48, "E": 8,
        "F": 16, "G": 16, "H": 16, "I": 16, "J": 12, "K": 12,
        "L": 22, "M": 15, "N": 36,
    }
    for col_letter, width in widths.items():
        ws.column_dimensions[col_letter].width = width

    # Instructions sheet
    inst = wb.create_sheet(title="Instructions")
    inst.append(["Column", "Required For", "Format / Notes"])
    for col_idx in range(1, 4):
        cell = inst.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill

    guide_rows = [
        ["subject", "Question Bank (optional in Quiz upload)", "Subject name for grouping (e.g., Computer Science, Mathematics)."],
        ["topic", "Question Bank (optional in Quiz upload)", "Topic name under the subject (e.g., Networking, Calculus)."],
        ["question_type", "All", "One of: mcq, fillup, match, true_false."],
        ["prompt", "All", "The question text. For fillup, use ___ to show the blank."],
        ["marks", "All (default 1)", "Positive number (e.g. 1, 2, 5)."],
        ["option_a .. option_f", "mcq", "Fill 2 to 6 options starting from option_a."],
        ["correct_answer", "mcq, fillup, true_false", "MCQ: A-F, 1-6, or exact option text. Fillup: variants separated by '|'. True/False: True or False."],
        ["case_sensitive", "fillup (optional)", "true or false (defaults to false)."],
        ["match_pairs", "match", "2 to 8 pairs in 'Left=Right | Left2=Right2' format."],
    ]
    for gr in guide_rows:
        inst.append(gr)
    inst.column_dimensions["A"].width = 22
    inst.column_dimensions["B"].width = 32
    inst.column_dimensions["C"].width = 72

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
