from datetime import datetime
import re
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.services.sql_databases import PREDEFINED_SQL_DB_KEYS, get_sql_database_detail


# --- Student Management ---
class StudentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=25)
    password: Optional[str] = Field(default=None, min_length=6, max_length=128)

    @field_validator("name", "phone")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class StudentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, min_length=7, max_length=25)
    is_active: Optional[bool] = None


class StudentOut(BaseModel):
    id: int
    name: str
    email: EmailStr
    phone: Optional[str] = None
    role: str
    is_active: bool
    created_at: datetime
    assigned_count: int = 0
    completed_count: int = 0
    average_percentage: Optional[float] = None

    model_config = {"from_attributes": True}


class StudentCreatedResponse(BaseModel):
    student: StudentOut
    initial_password: str


class StudentPasswordResetResponse(BaseModel):
    student_id: int
    email: EmailStr
    new_password: str


# --- Quiz & Question Management ---
QuestionType = Literal["mcq", "fillup", "match", "true_false", "coding", "sql"]
ALLOWED_JAVA_TYPES = {
    "int",
    "long",
    "double",
    "float",
    "short",
    "byte",
    "boolean",
    "char",
    "Integer",
    "Long",
    "Double",
    "Float",
    "Boolean",
    "Character",
    "String",
    "Object",
    "int[]",
    "long[]",
    "double[]",
    "boolean[]",
    "char[]",
    "String[]",
    "int[][]",
    "char[][]",
    "String[][]",
    "List<Integer>",
    "List<Long>",
    "List<Double>",
    "List<Boolean>",
    "List<String>",
    "List<List<Integer>>",
    "List<List<String>>",
    "List<int[]>",
    "Set<Integer>",
    "Set<String>",
    "Map<String, Integer>",
    "Map<Integer, Integer>",
    "Map<String, String>",
    "Map<String, List<String>>",
    "Map<Integer, List<Integer>>",
    "ListNode",
    "TreeNode",
    "Node",
    "void",
}

_JAVA_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*$")


def normalize_java_type(raw_type: str) -> str:
    """Normalize whitespace in generic/array Java type signatures (e.g., Map<String,Integer> -> Map<String, Integer>)."""
    text = re.sub(r"\s+", " ", str(raw_type or "")).strip()
    text = re.sub(r"\s*\[\s*\]", "[]", text)
    if "<" not in text:
        return text
    text = re.sub(r"\s*<\s*", "<", text)
    text = re.sub(r"\s*>\s*", ">", text)
    text = re.sub(r"\s*,\s*", ", ", text)
    # Collapse spaces between closing angle brackets before [] or > (e.g. List<List<String> >)
    text = re.sub(r">\s+>", ">>", text)
    return text


def _split_top_level_generic_args(arg_str: str) -> Optional[List[str]]:
    args: List[str] = []
    depth = 0
    buf: List[str] = []
    for ch in arg_str:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth < 0:
                return None
        elif ch == "," and depth == 0:
            item = "".join(buf).strip()
            if not item:
                return None
            args.append(item)
            buf = []
            continue
        buf.append(ch)
    if depth != 0:
        return None
    tail = "".join(buf).strip()
    if not tail:
        return None
    args.append(tail)
    return args


def is_valid_java_type(raw_type: str, allow_void: bool = False) -> bool:
    """Validate arbitrary Java primitive, array, generic collection, node, or custom class type names."""
    text = normalize_java_type(raw_type)
    if not text or len(text) > 200:
        return False
    if any(bad in text for bad in (";", "{", "}", "(", ")", "=", "\n", "\r", "'", '"', "/")):
        return False
    if text == "void":
        return allow_void

    while text.endswith("[]"):
        text = text[:-2].strip()
        if not text or text == "void":
            return False

    if "<" not in text:
        if ">" in text:
            return False
        if text == "?":
            return True
        if text.startswith("? extends "):
            return is_valid_java_type(text[len("? extends "):], allow_void=False)
        if text.startswith("? super "):
            return is_valid_java_type(text[len("? super "):], allow_void=False)
        return bool(_JAVA_IDENT_RE.match(text))

    lt_idx = text.find("<")
    if not text.endswith(">") or lt_idx <= 0:
        return False
    base = text[:lt_idx].strip()
    inner = text[lt_idx + 1 : -1].strip()
    if not _JAVA_IDENT_RE.match(base) or base in {
        "void", "int", "long", "double", "float", "short", "byte", "boolean", "char"
    }:
        return False
    args = _split_top_level_generic_args(inner)
    if not args:
        return False
    return all(is_valid_java_type(arg, allow_void=False) for arg in args)


_NODE_DEFINITION_COMMENTS = {
    "ListNode": (
        "/*\n"
        " * Definition for singly-linked list:\n"
        " * public class ListNode {\n"
        " *     public int val;\n"
        " *     public ListNode next;\n"
        " *     public ListNode() {}\n"
        " *     public ListNode(int val) { this.val = val; }\n"
        " *     public ListNode(int val, ListNode next) { this.val = val; this.next = next; }\n"
        " * }\n"
        " */\n"
    ),
    "TreeNode": (
        "/*\n"
        " * Definition for a binary tree node:\n"
        " * public class TreeNode {\n"
        " *     public int val;\n"
        " *     public TreeNode left;\n"
        " *     public TreeNode right;\n"
        " *     public TreeNode() {}\n"
        " *     public TreeNode(int val) { this.val = val; }\n"
        " *     public TreeNode(int val, TreeNode left, TreeNode right) {\n"
        " *         this.val = val; this.left = left; this.right = right;\n"
        " *     }\n"
        " * }\n"
        " */\n"
    ),
    "Node": (
        "/*\n"
        " * Definition for a graph Node:\n"
        " * public class Node {\n"
        " *     public int val;\n"
        " *     public List<Node> neighbors;\n"
        " *     public Node() { val = 0; neighbors = new ArrayList<>(); }\n"
        " *     public Node(int _val) { val = _val; neighbors = new ArrayList<>(); }\n"
        " *     public Node(int _val, ArrayList<Node> _neighbors) { val = _val; neighbors = _neighbors; }\n"
        " * }\n"
        " */\n"
    ),
}


def _build_default_java_starter(method_def: Dict[str, Any]) -> str:
    class_name = method_def.get("className") or "Solution"
    method_name = method_def.get("methodName") or "solve"
    return_type = normalize_java_type(method_def.get("returnType") or "int")
    params = method_def.get("params") or []
    param_str = ", ".join(f"{normalize_java_type(p['type'])} {p['name']}" for p in params)

    used_text = " ".join([return_type] + [normalize_java_type(p.get("type", "")) for p in params])
    node_header = "".join(
        _NODE_DEFINITION_COMMENTS[t]
        for t in ("ListNode", "TreeNode", "Node")
        if re.search(rf"\b{t}\b", used_text)
    )

    if return_type == "void":
        default_return = ""
    elif return_type.endswith("[]"):
        dims = 0
        elem = return_type
        while elem.endswith("[]"):
            dims += 1
            elem = elem[:-2].strip()
        raw_elem = elem.split("<", 1)[0].strip()
        brackets = "[0]" + "[]" * (dims - 1)
        default_return = f"        return new {raw_elem}{brackets};"
    elif return_type.startswith(("List<", "ArrayList<", "Collection<")):
        default_return = "        return new ArrayList<>();"
    elif return_type.startswith("LinkedList<"):
        default_return = "        return new LinkedList<>();"
    elif return_type.startswith(("Set<", "HashSet<", "LinkedHashSet<")):
        default_return = "        return new HashSet<>();"
    elif return_type.startswith("TreeSet<"):
        default_return = "        return new TreeSet<>();"
    elif return_type.startswith(("Map<", "HashMap<", "LinkedHashMap<")):
        default_return = "        return new HashMap<>();"
    elif return_type.startswith("TreeMap<"):
        default_return = "        return new TreeMap<>();"
    elif return_type.startswith(("Queue<", "Deque<", "ArrayDeque<")):
        default_return = "        return new ArrayDeque<>();"
    elif return_type.startswith("Stack<"):
        default_return = "        return new Stack<>();"
    else:
        default_return = {
            "int": "        return 0;",
            "short": "        return (short) 0;",
            "byte": "        return (byte) 0;",
            "long": "        return 0L;",
            "double": "        return 0.0;",
            "float": "        return 0.0f;",
            "boolean": "        return false;",
            "char": "        return '\\0';",
            "Integer": "        return 0;",
            "Long": "        return 0L;",
            "Double": "        return 0.0;",
            "Float": "        return 0.0f;",
            "Boolean": "        return false;",
            "Character": "        return '\\0';",
            "String": '        return "";',
        }.get(return_type, "        return null;")
    body = f"\n{default_return}\n" if default_return else "\n"
    return (
        "import java.util.*;\n\n"
        f"{node_header}"
        f"class {class_name} {{\n"
        f"    public {return_type} {method_name}({param_str}) {{{body}    }}\n"
        "}\n"
    )


def validate_and_normalize_question_payload(q_type: QuestionType, p: Dict[str, Any]) -> Dict[str, Any]:
    explanation = str(p.get("explanation") or "").strip()

    if q_type == "mcq":
        options = p.get("options")
        correct_idx = p.get("correct_option_index")
        if not isinstance(options, list) or not (2 <= len(options) <= 6):
            raise ValueError("MCQ requires 2 to 6 options")
        cleaned_options = [str(opt).strip() for opt in options]
        if any(not opt for opt in cleaned_options):
            raise ValueError("MCQ options cannot be empty")
        if not isinstance(correct_idx, int) or not (0 <= correct_idx < len(cleaned_options)):
            raise ValueError("MCQ correct_option_index is out of bounds")
        return {
            "options": cleaned_options,
            "correct_option_index": correct_idx,
            "explanation": explanation,
        }

    if q_type == "fillup":
        accepted = p.get("accepted_answers")
        if not isinstance(accepted, list) or len(accepted) < 1:
            raise ValueError("Fillup requires at least one accepted answer")
        cleaned_accepted = [str(a).strip() for a in accepted if str(a).strip()]
        if not cleaned_accepted:
            raise ValueError("Accepted answers cannot be empty")
        return {
            "accepted_answers": cleaned_accepted,
            "case_sensitive": bool(p.get("case_sensitive", False)),
            "explanation": explanation,
        }

    if q_type == "match":
        pairs = p.get("pairs")
        if not isinstance(pairs, list) or not (2 <= len(pairs) <= 8):
            raise ValueError("Match question requires 2 to 8 pairs")
        cleaned_pairs = []
        for pair in pairs:
            if not isinstance(pair, dict):
                raise ValueError("Each match pair must be an object with left and right")
            left = str(pair.get("left", "")).strip()
            right = str(pair.get("right", "")).strip()
            if not left or not right:
                raise ValueError("Match pair left and right values cannot be empty")
            cleaned_pairs.append({"left": left, "right": right})
        return {"pairs": cleaned_pairs, "explanation": explanation}

    if q_type == "coding":
        title = str(p.get("title", "")).strip()
        description = str(p.get("description", "")).strip()
        topic = str(p.get("topic", "") or "Java Coding").strip()
        subtopic = str(p.get("subtopic", "") or "").strip()
        difficulty = str(p.get("difficulty", "") or "Medium").strip()
        if difficulty not in {"Easy", "Medium", "Hard"}:
            difficulty = "Medium"
        hint = str(p.get("hint", "") or "").strip()

        if not title:
            raise ValueError("Coding question requires a title")
        if not description:
            raise ValueError("Coding question requires a description")

        raw_constraints = p.get("constraints") or []
        if isinstance(raw_constraints, str):
            raw_constraints = raw_constraints.splitlines()
        if not isinstance(raw_constraints, list):
            raise ValueError("Coding constraints must be a list of lines")
        constraints = [str(item).strip() for item in raw_constraints if str(item).strip()]

        raw_examples = p.get("example_testcases") or []
        if not isinstance(raw_examples, list):
            raise ValueError("example_testcases must be a list")
        example_testcases = []
        for ex in raw_examples:
            if not isinstance(ex, dict):
                raise ValueError("Each example testcase must be an object")
            ex_in = str(ex.get("input", "")).strip()
            ex_out = str(ex.get("output", "")).strip()
            ex_exp = str(ex.get("explanation", "") or ex.get("description", "") or "").strip()
            ex_img = str(ex.get("image", "") or ex.get("image_url", "") or "").strip()
            if not ex_in or not ex_out:
                raise ValueError("Each example testcase requires input and output")
            example_testcases.append({
                "input": ex_in,
                "output": ex_out,
                "explanation": ex_exp,
                "image": ex_img,
            })

        method_raw = p.get("method_definition")
        if not isinstance(method_raw, dict):
            raise ValueError("Coding question requires method_definition")
        class_name = str(method_raw.get("className", "") or "Solution").strip() or "Solution"
        method_name = str(method_raw.get("methodName", "")).strip()
        return_type = normalize_java_type(method_raw.get("returnType", "") or "int")
        comparison = str(method_raw.get("comparison", "") or "exact").strip()
        if comparison not in {"exact", "unordered_int_array", "unordered"}:
            comparison = "exact"
        if not method_name:
            raise ValueError("method_definition requires methodName")
        if not is_valid_java_type(return_type, allow_void=True):
            raise ValueError(f"Invalid Java returnType: {return_type}")

        raw_params = method_raw.get("params") or []
        if not isinstance(raw_params, list):
            raise ValueError("method_definition params must be a list")
        params = []
        for prm in raw_params:
            if not isinstance(prm, dict):
                raise ValueError("Each method parameter must have name and type")
            p_name = str(prm.get("name", "")).strip()
            p_type = normalize_java_type(prm.get("type", ""))
            if not p_name or not is_valid_java_type(p_type, allow_void=False):
                raise ValueError(f"Invalid method parameter: {p_name} ({p_type})")
            params.append({"name": p_name, "type": p_type})

        method_definition = {
            "className": class_name,
            "methodName": method_name,
            "returnType": return_type,
            "params": params,
            "comparison": comparison,
            "starter_code": "",
        }
        starter_code = str(method_raw.get("starter_code", "") or "").strip()
        method_definition["starter_code"] = starter_code or _build_default_java_starter(method_definition)

        solution = str(p.get("solution", "") or "").strip()
        if not solution:
            raise ValueError("Coding question requires a Java solution")

        raw_inputs = p.get("input_testcases") or []
        if not isinstance(raw_inputs, list) or len(raw_inputs) < 1:
            raise ValueError("Coding question requires at least 1 input testcase")
        input_testcases = []
        for idx, tc in enumerate(raw_inputs):
            if not isinstance(tc, dict):
                raise ValueError("Each input testcase must be an object")
            label = str(tc.get("label", "") or f"Test Case {idx + 1}").strip()
            tc_input = tc.get("input")
            if not isinstance(tc_input, dict):
                raise ValueError(f"Input testcase '{label}' must map parameter names to values")
            for prm in params:
                if prm["name"] not in tc_input:
                    raise ValueError(f"Input testcase '{label}' is missing parameter '{prm['name']}'")
            input_testcases.append({
                "label": label,
                "input": tc_input,
                "expected": tc.get("expected"),
                "is_sample": bool(tc.get("is_sample", idx < 2)),
            })

        return {
            "title": title,
            "description": description,
            "topic": topic,
            "subtopic": subtopic,
            "difficulty": difficulty,
            "hint": hint,
            "constraints": constraints,
            "example_testcases": example_testcases,
            "method_definition": method_definition,
            "solution": solution,
            "input_testcases": input_testcases,
        }

    if q_type == "sql":
        title = str(p.get("title", "")).strip()
        description = str(p.get("description", "")).strip()
        topic = str(p.get("topic", "") or "SQL").strip()
        subtopic = str(p.get("subtopic", "") or "").strip()
        difficulty = str(p.get("difficulty", "") or "Medium").strip()
        if difficulty not in {"Easy", "Medium", "Hard"}:
            difficulty = "Medium"
        hint = str(p.get("hint", "") or "").strip()

        if not title:
            raise ValueError("SQL question requires a title")
        if not description:
            raise ValueError("SQL question requires a description")

        database_key = str(
            p.get("database_key") or p.get("databaseKey") or ""
        ).strip().lower()
        db_detail = None
        if database_key:
            if database_key not in PREDEFINED_SQL_DB_KEYS:
                raise ValueError(
                    f"Unsupported database_key '{database_key}'. Choose one of: {', '.join(PREDEFINED_SQL_DB_KEYS)}"
                )
            db_detail = get_sql_database_detail(database_key)

        schema_sql = str(p.get("schema_sql") or p.get("schemaSql") or "").strip()
        if not schema_sql and not database_key:
            raise ValueError(
                "SQL question requires either a predefined database_key or schema_sql (CREATE TABLE statements with constraints/FKs)"
            )

        dialect = str(p.get("dialect") or "postgresql").strip() or "postgresql"
        order_sensitive = bool(p.get("order_sensitive", p.get("orderSensitive", False)))
        verification_query = str(p.get("verification_query") or p.get("verificationQuery") or "").strip()
        starter_code = str(p.get("starter_code") or "-- Write your PostgreSQL query below\n").rstrip() + "\n"
        solution = str(p.get("solution", "") or "").strip()
        if not solution:
            raise ValueError("SQL question requires the correct PostgreSQL solution query")

        raw_constraints = p.get("constraints") or []
        if isinstance(raw_constraints, str):
            raw_constraints = raw_constraints.splitlines()
        if not isinstance(raw_constraints, list):
            raise ValueError("SQL constraints must be a list of lines")
        constraints = [str(item).strip() for item in raw_constraints if str(item).strip()]

        raw_examples = p.get("example_testcases") or []
        if not isinstance(raw_examples, list):
            raise ValueError("example_testcases must be a list")
        example_testcases = []
        for ex in raw_examples:
            if not isinstance(ex, dict):
                raise ValueError("Each example testcase must be an object")
            ex_in = str(ex.get("input", "")).strip()
            ex_out = str(ex.get("output", "")).strip()
            ex_exp = str(ex.get("explanation", "") or ex.get("description", "") or "").strip()
            ex_img = str(ex.get("image", "") or ex.get("image_url", "") or "").strip()
            if not ex_in or not ex_out:
                raise ValueError("Each example testcase requires input and output")
            example_testcases.append({
                "input": ex_in,
                "output": ex_out,
                "explanation": ex_exp,
                "image": ex_img,
            })

        raw_inputs = p.get("input_testcases") or []
        if not isinstance(raw_inputs, list):
            raise ValueError("SQL input_testcases must be a list")
        if len(raw_inputs) < 1:
            if database_key and db_detail is not None:
                total_rows = sum((db_detail.get("table_row_counts") or {}).values())
                raw_inputs = [
                    {
                        "label": f"{db_detail['name']} ({total_rows} rows)" if total_rows else db_detail["name"],
                        "seed_sql": "",
                        "use_predefined_seed": True,
                        "expected": None,
                        "is_sample": True,
                    }
                ]
            else:
                raise ValueError("SQL question requires at least 1 input dataset testcase")
        input_testcases = []
        for idx, tc in enumerate(raw_inputs):
            if not isinstance(tc, dict):
                raise ValueError("Each SQL input testcase must be an object")
            label = str(tc.get("label", "") or f"Dataset {idx + 1}").strip()
            seed_sql = str(
                tc.get("seed_sql")
                if tc.get("seed_sql") is not None
                else tc.get("seedSql", "")
            ).strip()
            use_predefined_seed = bool(
                tc.get("use_predefined_seed")
                if tc.get("use_predefined_seed") is not None
                else tc.get("usePredefinedSeed", bool(database_key) and not seed_sql)
            )
            tc_schema = str(
                tc.get("schema_sql")
                if tc.get("schema_sql") is not None
                else tc.get("schemaSql", "")
            ).strip()
            tc_order = tc.get("order_sensitive")
            if tc_order is None:
                tc_order = tc.get("orderSensitive")
            item: Dict[str, Any] = {
                "label": label,
                "seed_sql": seed_sql,
                "use_predefined_seed": use_predefined_seed,
                "expected": tc.get("expected"),
                "is_sample": bool(tc.get("is_sample", idx < 2)),
            }
            if tc_schema:
                item["schema_sql"] = tc_schema
            if tc_order is not None:
                item["order_sensitive"] = bool(tc_order)
            input_testcases.append(item)

        return {
            "title": title,
            "description": description,
            "topic": topic,
            "subtopic": subtopic,
            "difficulty": difficulty,
            "hint": hint,
            "constraints": constraints,
            "example_testcases": example_testcases,
            "database_key": database_key,
            "database_name": db_detail["name"] if db_detail is not None else "",
            "schema_sql": schema_sql,
            "dialect": dialect,
            "order_sensitive": order_sensitive,
            "verification_query": verification_query,
            "starter_code": starter_code,
            "solution": solution,
            "input_testcases": input_testcases,
        }

    # true_false
    correct_answer = p.get("correct_answer")
    if not isinstance(correct_answer, bool):
        raise ValueError("True/False question requires a boolean correct_answer")
    return {"correct_answer": correct_answer, "explanation": explanation}


class QuizSectionIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=120)
    description: Optional[str] = Field(default="", max_length=500)
    allowed_types: List[QuestionType] = Field(
        default_factory=lambda: ["mcq", "fillup", "match", "true_false", "coding", "sql"]
    )
    questions_to_ask: Optional[int] = Field(default=None, ge=1, le=500)

    @field_validator("id", "title")
    @classmethod
    def clean_section_fields(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Section id and title cannot be blank")
        return cleaned


class QuizSectionOut(BaseModel):
    id: str
    title: str
    description: Optional[str] = ""
    allowed_types: List[str] = Field(default_factory=list)
    questions_to_ask: Optional[int] = None


class QuestionIn(BaseModel):
    question_type: QuestionType
    prompt: str = Field(min_length=1, max_length=4000)
    marks: float = Field(default=1.0, gt=0, le=100)
    payload: Dict[str, Any]
    bank_item_id: Optional[int] = None
    section_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Question prompt cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_payload_by_type(self) -> "QuestionIn":
        self.payload = validate_and_normalize_question_payload(self.question_type, self.payload or {})
        return self


class QuestionOut(BaseModel):
    id: int
    order_index: int
    bank_item_id: Optional[int] = None
    section_id: Optional[str] = None
    question_type: QuestionType
    prompt: str
    marks: float
    payload: Dict[str, Any]

    model_config = {"from_attributes": True}


# --- Question Bank ---
class QuestionBankItemCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=120)
    question_type: QuestionType
    prompt: str = Field(min_length=1, max_length=4000)
    marks: float = Field(default=1.0, gt=0, le=100)
    is_practice: bool = True
    payload: Dict[str, Any]

    @field_validator("subject", "topic", "prompt")
    @classmethod
    def clean_non_empty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_payload_by_type(self) -> "QuestionBankItemCreate":
        self.payload = validate_and_normalize_question_payload(self.question_type, self.payload or {})
        return self


class QuestionBankItemUpdate(BaseModel):
    subject: Optional[str] = Field(default=None, min_length=1, max_length=120)
    topic: Optional[str] = Field(default=None, min_length=1, max_length=120)
    question_type: Optional[QuestionType] = None
    prompt: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    marks: Optional[float] = Field(default=None, gt=0, le=100)
    is_practice: Optional[bool] = None
    explanation: Optional[str] = Field(default=None, max_length=4000)
    payload: Optional[Dict[str, Any]] = None

    @field_validator("subject", "topic", "prompt")
    @classmethod
    def clean_optional_non_empty(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class BulkDeleteBankRequest(BaseModel):
    item_ids: List[int] = Field(min_length=1, max_length=5000)


class BulkDeleteBankResponse(BaseModel):
    deleted_count: int


class QuestionBankItemOut(BaseModel):
    id: int
    subject: str
    topic: str
    question_type: QuestionType
    prompt: str
    marks: float
    is_practice: bool = True
    practice_order: int = 0
    payload: Dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


class PracticeOrderUpdateRequest(BaseModel):
    ordered_ids: List[int] = Field(min_length=1, max_length=2000)


class PracticeOrderUpdateResponse(BaseModel):
    updated_count: int
    ordered_ids: List[int]


class PracticeTopicOrderUpdateRequest(BaseModel):
    question_type: Literal["coding", "sql"]
    ordered_topics: List[str] = Field(min_length=1, max_length=500)


class PracticeTopicOrderOut(BaseModel):
    question_type: str
    ordered_topics: List[str]


class QuestionBankTopicGroup(BaseModel):
    topic: str
    count: int
    items: List[QuestionBankItemOut]


class QuestionBankSubjectGroup(BaseModel):
    subject: str
    total_count: int
    topics: List[QuestionBankTopicGroup]


class QuestionBankListResponse(BaseModel):
    total_count: int
    page: Optional[int] = None
    page_size: Optional[int] = None
    total_pages: Optional[int] = None
    subjects: List[str]
    topics: List[str]
    practice_topic_orders: Dict[str, List[str]] = Field(default_factory=dict)
    groups: List[QuestionBankSubjectGroup]
    items: List[QuestionBankItemOut]


class BulkUploadBankResponse(BaseModel):
    imported_count: int
    items: List[QuestionBankItemOut]


class ParsedQuestionPreview(BaseModel):
    subject: str
    topic: str
    question_type: QuestionType
    prompt: str
    marks: float
    is_practice: bool = True
    payload: Dict[str, Any]
    bank_item_id: Optional[int] = None


class ParseUploadQuestionsResponse(BaseModel):
    count: int
    saved_to_bank_count: int
    questions: List[ParsedQuestionPreview]


class QuizCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: Optional[str] = Field(default="", max_length=2000)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    passing_percentage: float = Field(default=50.0, ge=0, le=100)
    max_violations: int = Field(default=3, ge=1, le=10)
    shuffle_questions: bool = False
    show_answer: bool = False
    is_course_quiz: bool = False
    questions_to_ask: Optional[int] = Field(default=None, ge=1, le=5000)
    max_attempts: int = Field(default=1, ge=1, le=100)
    sections: List[QuizSectionIn] = Field(default_factory=list)
    questions: List[QuestionIn] = Field(min_length=1)

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Quiz title cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_question_limit(self) -> "QuizCreate":
        if self.questions_to_ask is not None and self.questions_to_ask > len(self.questions):
            raise ValueError(
                f"Questions to ask ({self.questions_to_ask}) cannot exceed total questions in pool ({len(self.questions)})."
            )
        if self.sections:
            section_ids = [sec.id for sec in self.sections]
            if len(section_ids) != len(set(section_ids)):
                raise ValueError("Section IDs must be unique.")
        return self


class QuizUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    duration_minutes: Optional[int] = Field(default=None, ge=1, le=240)
    passing_percentage: Optional[float] = Field(default=None, ge=0, le=100)
    max_violations: Optional[int] = Field(default=None, ge=1, le=10)
    shuffle_questions: Optional[bool] = None
    show_answer: Optional[bool] = None
    is_course_quiz: Optional[bool] = None
    questions_to_ask: Optional[int] = Field(default=None, ge=1, le=5000)
    max_attempts: Optional[int] = Field(default=None, ge=1, le=100)
    sections: Optional[List[QuizSectionIn]] = None
    questions: Optional[List[QuestionIn]] = Field(default=None, min_length=1)


class QuizSummaryOut(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    duration_minutes: int
    passing_percentage: float
    max_violations: int
    shuffle_questions: bool
    show_answer: bool = False
    is_course_quiz: bool = False
    questions_to_ask: Optional[int] = None
    effective_question_count: int
    max_attempts: int
    sections: List[QuizSectionOut] = Field(default_factory=list)
    question_count: int
    total_marks: float
    assigned_count: int
    completed_count: int
    created_at: datetime


class QuizDetailOut(QuizSummaryOut):
    questions: List[QuestionOut]


# --- Assignments ---
class AssignQuizRequest(BaseModel):
    student_ids: List[int] = Field(min_length=1)
    due_at: Optional[datetime] = None


class AssignmentOut(BaseModel):
    id: int
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    status: str
    due_at: Optional[datetime] = None
    assigned_at: datetime


class AssignQuizResponse(BaseModel):
    created: List[AssignmentOut]
    already_assigned_student_ids: List[int]


# --- Results & Analytics ---
class ViolationLogOut(BaseModel):
    id: int
    violation_type: str
    details: Optional[str] = None
    occurred_at: datetime

    model_config = {"from_attributes": True}


class AttemptResultRow(BaseModel):
    row_key: str
    assignment_id: int
    attempt_id: Optional[int] = None
    attempt_number: Optional[int] = None
    max_attempts: int = 1
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    student_phone: Optional[str] = None
    assignment_status: str
    attempt_status: Optional[str] = None
    score: Optional[float] = None
    max_score: Optional[float] = None
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int = 0
    started_at: Optional[datetime] = None
    submitted_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None


class AttemptDetailOut(BaseModel):
    attempt_id: int
    attempt_number: int
    max_attempts: int
    quiz_id: int
    quiz_title: str
    student_id: int
    student_name: str
    student_email: EmailStr
    student_phone: Optional[str] = None
    status: str
    score: Optional[float] = None
    max_score: float
    percentage: Optional[float] = None
    passed: Optional[bool] = None
    violation_count: int
    max_violations: int
    started_at: datetime
    submitted_at: Optional[datetime] = None
    graded_details: List[Dict[str, Any]]
    violations: List[ViolationLogOut]


class QuizResultsResponse(BaseModel):
    quiz: QuizSummaryOut
    summary: Dict[str, Any]
    results: List[AttemptResultRow]


class StudentResultsResponse(BaseModel):
    student: StudentOut
    summary: Dict[str, Any]
    results: List[AttemptResultRow]
