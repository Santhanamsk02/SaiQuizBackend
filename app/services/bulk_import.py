import base64
import csv
import io
import json
import mimetypes
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape as xml_escape

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.schemas.admin import _build_default_java_starter, normalize_java_type, validate_and_normalize_question_payload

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
    "explanation",
    "is_practice",
    "title",
    "difficulty",
    "description",
    "hint",
    "constraints",
    "example_testcases",
    "method_definition",
    "starter_code",
    "solution",
    "input_testcases",
]

SAMPLE_TWO_SUM_STARTER = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public int[] twoSum(int[] nums, int target) {\n"
    "        return new int[0];\n"
    "    }\n"
    "}\n"
)

SAMPLE_TWO_SUM_SOLUTION = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public int[] twoSum(int[] nums, int target) {\n"
    "        Map<Integer, Integer> seen = new HashMap<>();\n"
    "        for (int i = 0; i < nums.length; i++) {\n"
    "            int need = target - nums[i];\n"
    "            if (seen.containsKey(need)) {\n"
    "                return new int[] { seen.get(need), i };\n"
    "            }\n"
    "            seen.put(nums[i], i);\n"
    "        }\n"
    "        return new int[0];\n"
    "    }\n"
    "}\n"
)

SAMPLE_LEVEL_ORDER_STARTER = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public List<List<Integer>> levelOrder(TreeNode root) {\n"
    "        return new ArrayList<>();\n"
    "    }\n"
    "}\n"
)

SAMPLE_LEVEL_ORDER_SOLUTION = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public List<List<Integer>> levelOrder(TreeNode root) {\n"
    "        List<List<Integer>> res = new ArrayList<>();\n"
    "        if (root == null) return res;\n"
    "        Queue<TreeNode> q = new ArrayDeque<>();\n"
    "        q.offer(root);\n"
    "        while (!q.isEmpty()) {\n"
    "            int sz = q.size();\n"
    "            List<Integer> level = new ArrayList<>();\n"
    "            for (int i = 0; i < sz; i++) {\n"
    "                TreeNode cur = q.poll();\n"
    "                level.add(cur.val);\n"
    "                if (cur.left != null) q.offer(cur.left);\n"
    "                if (cur.right != null) q.offer(cur.right);\n"
    "            }\n"
    "            res.add(level);\n"
    "        }\n"
    "        return res;\n"
    "    }\n"
    "}\n"
)

SAMPLE_REVERSE_LIST_STARTER = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public ListNode reverseList(ListNode head) {\n"
    "        return null;\n"
    "    }\n"
    "}\n"
)

SAMPLE_REVERSE_LIST_SOLUTION = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public ListNode reverseList(ListNode head) {\n"
    "        ListNode prev = null, cur = head;\n"
    "        while (cur != null) {\n"
    "            ListNode next = cur.next;\n"
    "            cur.next = prev;\n"
    "            prev = cur;\n"
    "            cur = next;\n"
    "        }\n"
    "        return prev;\n"
    "    }\n"
    "}\n"
)

SAMPLE_GROUP_ANAGRAMS_STARTER = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public List<List<String>> groupAnagrams(String[] strs) {\n"
    "        return new ArrayList<>();\n"
    "    }\n"
    "}\n"
)

SAMPLE_GROUP_ANAGRAMS_SOLUTION = (
    "import java.util.*;\n\n"
    "class Solution {\n"
    "    public List<List<String>> groupAnagrams(String[] strs) {\n"
    "        Map<String, List<String>> groups = new HashMap<>();\n"
    "        for (String s : strs) {\n"
    "            char[] ch = s.toCharArray();\n"
    "            Arrays.sort(ch);\n"
    "            String key = new String(ch);\n"
    "            groups.computeIfAbsent(key, k -> new ArrayList<>()).add(s);\n"
    "        }\n"
    "        return new ArrayList<>(groups.values());\n"
    "    }\n"
    "}\n"
)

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
        "Queue follows FIFO (First In First Out) order.",
        "true",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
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
        "HTTP stands for HyperText Transfer Protocol.",
        "true",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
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
        "HTTP uses port 80, HTTPS uses port 443, and SSH uses port 22.",
        "true",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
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
        "All four Coffman conditions are required for a deadlock to occur.",
        "false",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
    ],
    [
        "Java Coding",
        "Arrays & Hashing",
        "coding",
        "Given an array of integers nums and an integer target, return indices of the two numbers adding up to target.",
        10,
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "true",
        "Two Sum",
        "Easy",
        "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target. You may not use the same element twice.",
        "Use a HashMap to store value -> index while scanning once from left to right.",
        "2 <= nums.length <= 10^4\n-10^9 <= nums[i] <= 10^9\nOnly one valid answer exists.",
        "Input: nums = [2, 7, 11, 15], target = 9 | Output: [0, 1] | Explanation: nums[0] + nums[1] == 9 | Image: https://example.com/two-sum-example.png\nInput: nums = [3, 2, 4], target = 6 | Output: [1, 2] | Explanation: nums[1] + nums[2] == 6",
        "int[] twoSum(int[] nums, int target) | comparison=unordered_int_array | class=Solution",
        SAMPLE_TWO_SUM_STARTER,
        SAMPLE_TWO_SUM_SOLUTION,
        "Sample 1 | nums=[2,7,11,15], target=9 | expected=[0,1] | sample=true\nSample 2 | nums=[3,2,4], target=6 | expected=[1,2] | sample=true\nDuplicates | nums=[3,3], target=6 | sample=false",
    ],
    [
        "Java Coding",
        "Trees & BFS",
        "coding",
        "Given the root of a binary tree, return the level order traversal of its nodes' values.",
        15,
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "true",
        "Binary Tree Level Order Traversal",
        "Medium",
        "Given the root of a binary tree, return the level order traversal of its nodes' values (from left to right, level by level).",
        "Use a Queue<TreeNode> and process one level at a time.",
        "The number of nodes in the tree is in the range [0, 2000].\n-1000 <= Node.val <= 1000",
        "Input: root = [3,9,20,null,null,15,7] | Output: [[3],[9,20],[15,7]] | Explanation: Level 0 has [3], level 1 has [9,20], level 2 has [15,7].\nInput: root = [1] | Output: [[1]] | Explanation: Single root node.",
        "List<List<Integer>> levelOrder(TreeNode root) | comparison=exact | class=Solution",
        SAMPLE_LEVEL_ORDER_STARTER,
        SAMPLE_LEVEL_ORDER_SOLUTION,
        "Sample 1 | root=[3,9,20,null,null,15,7] | expected=[[3],[9,20],[15,7]] | sample=true\nSample 2 | root=[1] | expected=[[1]] | sample=true\nEmpty Tree | root=[] | sample=false",
    ],
    [
        "Java Coding",
        "Linked List",
        "coding",
        "Given the head of a singly linked list, reverse the list and return the reversed list.",
        10,
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "true",
        "Reverse Linked List",
        "Easy",
        "Given the head of a singly linked list, reverse the list, and return the reversed list.",
        "Maintain prev and cur pointers and reverse links iteratively.",
        "The number of nodes in the list is the range [0, 5000].\n-5000 <= Node.val <= 5000",
        "Input: head = [1,2,3,4,5] | Output: [5,4,3,2,1] | Explanation: Reversed singly linked list.\nInput: head = [1,2] | Output: [2,1] | Explanation: Two nodes swapped.",
        "ListNode reverseList(ListNode head) | comparison=exact | class=Solution",
        SAMPLE_REVERSE_LIST_STARTER,
        SAMPLE_REVERSE_LIST_SOLUTION,
        "Sample 1 | head=[1,2,3,4,5] | expected=[5,4,3,2,1] | sample=true\nSample 2 | head=[1,2] | expected=[2,1] | sample=true\nEmpty List | head=[] | sample=false",
    ],
    [
        "Java Coding",
        "Strings & Hashing",
        "coding",
        "Given an array of strings strs, group the anagrams together. Return a List<List<String>> in any order.",
        15,
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "true",
        "Group Anagrams",
        "Medium",
        "Given an array of strings strs, group the anagrams together. You can return the answer in any order.",
        "Sort characters of each string to use as a HashMap canonical key.",
        "1 <= strs.length <= 10^4\n0 <= strs[i].length <= 100\nstrs[i] consists of lowercase English letters.",
        'Input: strs = ["eat","tea","tan","ate","nat","bat"] | Output: [["bat"],["nat","tan"],["ate","eat","tea"]] | Explanation: Words with identical sorted letters belong to the same group.',
        "List<List<String>> groupAnagrams(String[] strs) | comparison=unordered | class=Solution",
        SAMPLE_GROUP_ANAGRAMS_STARTER,
        SAMPLE_GROUP_ANAGRAMS_SOLUTION,
        'Sample 1 | strs=["eat","tea","tan","ate","nat","bat"] | expected=[["bat"],["nat","tan"],["ate","eat","tea"]] | sample=true\nSingle Empty | strs=[""] | expected=[[""]] | sample=true\nTwo Singles | strs=["a","b"] | sample=false',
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
    "coding": "coding",
    "code": "coding",
    "java": "coding",
    "java_coding": "coding",
    "java coding": "coding",
    "leetcode": "coding",
    "programming": "coding",
}


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    text = str(val).replace("_x000D_\n", "\n").replace("_x000D_", "\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _parse_bool(val: str, default: bool | None = None) -> bool | None:
    norm = val.strip().lower()
    if norm in {"true", "t", "yes", "y", "1"}:
        return True
    if norm in {"false", "f", "no", "n", "0"}:
        return False
    return default


def _split_top_level(text: str, delimiter: str = ",") -> List[str]:
    """Split text by delimiter outside brackets [] / {} / () and quotes."""
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    in_quote: str | None = None
    escape_next = False

    for ch in text:
        if escape_next:
            buf.append(ch)
            escape_next = False
            continue
        if ch == "\\" and in_quote:
            buf.append(ch)
            escape_next = True
            continue
        if ch in ('"', "'"):
            if in_quote == ch:
                in_quote = None
            elif in_quote is None:
                in_quote = ch
            buf.append(ch)
            continue
        if in_quote is None:
            if ch in "[{(":
                depth += 1
            elif ch in "]})":
                depth = max(0, depth - 1)
            elif ch == delimiter and depth == 0:
                part = "".join(buf).strip()
                if part:
                    parts.append(part)
                buf = []
                continue
        buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_java_params(raw_params: str) -> List[str]:
    """Split Java method parameter declarations at commas outside generic brackets <>."""
    parts: List[str] = []
    buf: List[str] = []
    angle_depth = 0
    for ch in raw_params:
        if ch == "<":
            angle_depth += 1
        elif ch == ">":
            angle_depth = max(0, angle_depth - 1)
        elif ch == "," and angle_depth == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _coerce_java_typed_value(raw_val: str, java_type: str) -> Any:
    java_type = normalize_java_type(java_type)
    text = raw_val.strip()
    if java_type == "void":
        return None
    if java_type == "String":
        if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
            if text.startswith('"'):
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    return text[1:-1]
            return text[1:-1]
        return text
    if java_type in {"char", "Character"}:
        if java_type == "Character" and text.lower() == "null":
            return None
        if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
            inner = text[1:-1]
            return inner[0] if inner else ""
        return text[0] if text else ""
    if java_type in {"boolean", "Boolean"}:
        if java_type == "Boolean" and text.lower() == "null":
            return None
        parsed = _parse_bool(text, default=None)
        if parsed is None:
            raise ValueError(f"Expected boolean value, got '{raw_val}'.")
        return parsed
    if java_type in {"int", "long", "short", "byte", "Integer", "Long", "Short", "Byte"}:
        if java_type in {"Integer", "Long", "Short", "Byte"} and text.lower() == "null":
            return None
        return int(text)
    if java_type in {"double", "float", "Double", "Float"}:
        if java_type in {"Double", "Float"} and text.lower() == "null":
            return None
        return float(text)
    if (
        java_type.endswith("[]")
        or java_type.startswith((
            "List<", "ArrayList<", "LinkedList<",
            "Set<", "HashSet<", "LinkedHashSet<", "TreeSet<",
            "Queue<", "Deque<", "ArrayDeque<", "Stack<",
            "Collection<", "Iterable<",
        ))
        or java_type in {"ListNode", "TreeNode", "Node"}
    ):
        if not text:
            return []
        if text.lower() == "null":
            return None
        normalized = text if text.startswith("[") else f"[{text}]"
        return json.loads(normalized)
    if java_type.startswith(("Map<", "HashMap<", "LinkedHashMap<", "TreeMap<")):
        if not text:
            return {}
        if text.lower() == "null":
            return None
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected JSON object for {java_type}, got '{raw_val}'.")
        return loaded
    if text.lower() == "null":
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _parse_match_pairs(raw: str) -> List[Dict[str, str]]:
    if not raw.strip():
        return []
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


def _parse_coding_constraints(raw: str) -> List[str]:
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        loaded = json.loads(text)
        if isinstance(loaded, list):
            return [str(x).strip() for x in loaded if str(x).strip()]
    return [line.strip().lstrip("-*•").strip() for line in re.split(r"(?:\|\||\n|;)", text) if line.strip()]


def _parse_coding_examples(raw: str) -> List[Dict[str, str]]:
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        loaded = json.loads(text)
        if not isinstance(loaded, list):
            raise ValueError("example_testcases JSON must be a list.")
        return [
            {
                "input": str(item.get("input", "")).strip(),
                "output": str(item.get("output", "")).strip(),
                "explanation": str(item.get("explanation") or item.get("description") or "").strip(),
                "image": str(item.get("image") or item.get("image_url") or "").strip(),
            }
            for item in loaded
        ]

    examples: List[Dict[str, str]] = []
    lines = [line.strip() for line in re.split(r"(?:\|\||\n)", text) if line.strip()]
    for line in lines:
        low_line = line.lower()
        if low_line.startswith("__docx_image__:"):
            img_val = line.split(":", 1)[1].strip()
            if examples and img_val:
                examples[-1]["image"] = img_val
            continue
        if (low_line.startswith("image:") or low_line.startswith("img:") or low_line.startswith("image_url:")) and "|" not in line and "=>" not in line:
            img_val = line.split(":", 1)[1].strip()
            if examples and img_val:
                examples[-1]["image"] = img_val
            continue

        if "=>" in line:
            segs = [s.strip() for s in line.split("=>")]
        else:
            segs = [s.strip() for s in line.split("|")]
        if len(segs) < 2:
            raise ValueError(
                f"Invalid example testcase '{line}'. Use 'Input: ... | Output: ... | Explanation: ... | Image: ...'."
            )

        def _strip_prefix(val: str, prefixes: Tuple[str, ...]) -> str:
            low = val.lower()
            for p in prefixes:
                if low.startswith(p):
                    return val[len(p):].strip()
            return val

        ex_in = _strip_prefix(segs[0], ("input:", "in:"))
        ex_out = _strip_prefix(segs[1], ("output:", "expected:", "out:"))
        ex_exp = ""
        ex_img = ""
        for extra_seg in segs[2:]:
            low_seg = extra_seg.lower()
            if low_seg.startswith("image:") or low_seg.startswith("img:") or low_seg.startswith("image_url:"):
                ex_img = _strip_prefix(extra_seg, ("image_url:", "image:", "img:"))
            elif not ex_exp:
                ex_exp = _strip_prefix(extra_seg, ("explanation:", "description:", "desc:"))
            else:
                ex_exp = f"{ex_exp} | {extra_seg}".strip()
        examples.append({
            "input": ex_in,
            "output": ex_out,
            "explanation": ex_exp,
            "image": ex_img,
        })
    return examples


def _parse_method_definition(raw: str, starter_override: str = "") -> Dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("method_definition is required for coding questions.")

    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("method_definition JSON must be an object.")
        if starter_override.strip() and not parsed.get("starter_code"):
            parsed["starter_code"] = starter_override.strip()
        if not parsed.get("starter_code"):
            parsed["starter_code"] = _build_default_java_starter(parsed)
        return parsed

    parts = [p.strip() for p in text.split("|") if p.strip()]
    sig_part = parts[0]
    class_name = "Solution"
    comparison = "exact"

    for extra in parts[1:]:
        low = extra.lower()
        if low.startswith("class=") or low.startswith("classname="):
            class_name = extra.split("=", 1)[1].strip() or "Solution"
        elif low.startswith("comparison="):
            comparison = extra.split("=", 1)[1].strip() or "exact"
        elif low in {"exact", "unordered_int_array", "unordered"}:
            comparison = low

    m = re.match(r"^(?:public\s+)?(.+?)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s*$", sig_part)
    if not m:
        raise ValueError(
            f"Invalid method_definition '{sig_part}'. Expected JSON or Java signature like 'List<List<Integer>> levelOrder(TreeNode root)'."
        )

    return_type, method_name, raw_params = (
        normalize_java_type(m.group(1)),
        m.group(2).strip(),
        m.group(3).strip(),
    )
    params: List[Dict[str, str]] = []
    if raw_params:
        for prm in _split_java_params(raw_params):
            pm = re.match(r"^(.+?)\s+([A-Za-z_][A-Za-z0-9_]*)$", prm.strip())
            if not pm:
                raise ValueError(f"Invalid method parameter '{prm}' in '{sig_part}'. Expected '<Type> <name>'.")
            params.append({"type": normalize_java_type(pm.group(1)), "name": pm.group(2).strip()})

    method_def: Dict[str, Any] = {
        "className": class_name,
        "methodName": method_name,
        "returnType": return_type,
        "params": params,
        "comparison": comparison,
        "starter_code": starter_override.strip(),
    }
    if not method_def["starter_code"]:
        method_def["starter_code"] = _build_default_java_starter(method_def)
    return method_def


def _parse_input_testcases(raw: str, method_def: Dict[str, Any]) -> List[Dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("input_testcases is required for coding questions.")

    if text.startswith("["):
        loaded = json.loads(text)
        if not isinstance(loaded, list) or not loaded:
            raise ValueError("input_testcases JSON must be a non-empty list.")
        return loaded

    param_types = {p["name"]: p["type"] for p in method_def.get("params", [])}
    return_type = method_def.get("returnType", "int")
    lines = [line.strip() for line in re.split(r"(?:\|\||\n)", text) if line.strip()]
    cases: List[Dict[str, Any]] = []

    for idx, line in enumerate(lines):
        segs = _split_top_level(line, "|")
        label = f"Test Case {idx + 1}"
        input_map: Dict[str, Any] = {}
        expected_val: Any = None
        has_expected = return_type == "void"
        is_sample = idx < 2

        for seg in segs:
            # Handle input assignments or metadata segments
            low = seg.lower()
            if low.startswith("expected="):
                expected_val = _coerce_java_typed_value(seg.split("=", 1)[1], return_type)
                has_expected = True
            elif low.startswith("sample="):
                parsed_bool = _parse_bool(seg.split("=", 1)[1], default=True)
                is_sample = bool(parsed_bool)
            elif "=" in seg:
                # One or multiple param=val pairs separated by commas outside []
                assignments = _split_top_level(seg, ",")
                for assign in assignments:
                    if "=" not in assign:
                        raise ValueError(f"Invalid testcase fragment '{assign}'. Use param=value.")
                    k, v = assign.split("=", 1)
                    k_clean = k.strip()
                    k_low = k_clean.lower()
                    if k_low == "expected":
                        expected_val = _coerce_java_typed_value(v, return_type)
                        has_expected = True
                    elif k_low == "sample":
                        is_sample = bool(_parse_bool(v, default=True))
                    else:
                        p_type = param_types.get(k_clean, "String")
                        input_map[k_clean] = _coerce_java_typed_value(v, p_type)
            else:
                label = seg

        if not has_expected and is_sample:
            # Allow expected to be omitted even on sample if desired? Actually only require input params; expected can be auto-computed from solution!
            expected_val = None
        cases.append({
            "label": label,
            "input": input_map,
            "expected": expected_val if has_expected else None,
            "is_sample": is_sample,
        })

    if not cases:
        raise ValueError("At least one input testcase is required.")
    return cases


def _parse_row_dict(
    row: Dict[str, Any],
    row_num: int,
    default_subject: str,
    default_topic: str,
    default_is_practice: bool = True,
) -> Dict[str, Any]:
    norm_row = {str(k).strip().lower().replace(" ", "_"): _clean_cell(v) for k, v in row.items() if k is not None}

    raw_type = norm_row.get("question_type") or norm_row.get("type") or ""
    q_type = TYPE_ALIASES.get(raw_type.strip().lower())
    if not q_type:
        raise ValueError(
            f"Row {row_num}: invalid question_type '{raw_type}'. Expected mcq, fillup, match, true_false, or coding."
        )

    prompt = norm_row.get("prompt") or norm_row.get("question") or norm_row.get("title") or ""
    if not prompt:
        raise ValueError(f"Row {row_num}: prompt (or title for coding) is required.")

    raw_marks = norm_row.get("marks", "")
    try:
        marks = float(raw_marks) if raw_marks else (10.0 if q_type == "coding" else 1.0)
    except ValueError as exc:
        raise ValueError(f"Row {row_num}: invalid marks '{raw_marks}'.") from exc
    if marks <= 0 or marks > 100:
        raise ValueError(f"Row {row_num}: marks must be between 0 and 100.")

    subject = norm_row.get("subject") or ("Java Coding" if q_type == "coding" and default_subject == "General" else default_subject) or "General"
    topic = norm_row.get("topic") or default_topic or "General"
    explanation = (norm_row.get("explanation") or norm_row.get("answer_explanation") or "").strip()

    raw_is_practice = (
        norm_row.get("is_practice")
        or norm_row.get("ispractice")
        or norm_row.get("practice")
        or norm_row.get("is_for_practice")
        or ""
    )
    if raw_is_practice:
        parsed_practice = _parse_bool(raw_is_practice, default=None)
        if parsed_practice is None:
            raise ValueError(f"Row {row_num}: invalid is_practice '{raw_is_practice}'. Use true or false.")
        is_practice = parsed_practice
    else:
        is_practice = bool(default_is_practice)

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
        payload = {"options": options, "correct_option_index": correct_idx, "explanation": explanation}

    elif q_type == "fillup":
        ans_raw = norm_row.get("correct_answer", "")
        accepted = [a.strip() for a in re.split(r"[|;]+", ans_raw) if a.strip()]
        if not accepted:
            raise ValueError(f"Row {row_num}: correct_answer is required for Fillup.")
        case_sensitive = _parse_bool(norm_row.get("case_sensitive", "false"), default=False)
        payload = {
            "accepted_answers": accepted,
            "case_sensitive": bool(case_sensitive),
            "explanation": explanation,
        }

    elif q_type == "match":
        pairs_raw = norm_row.get("match_pairs") or norm_row.get("pairs") or norm_row.get("correct_answer") or ""
        try:
            pairs = _parse_match_pairs(pairs_raw)
        except ValueError as exc:
            raise ValueError(f"Row {row_num}: {exc}") from exc
        if not (2 <= len(pairs) <= 8):
            raise ValueError(f"Row {row_num}: Match requires 2 to 8 pairs (e.g. 'HTTP=80 | HTTPS=443').")
        payload = {"pairs": pairs, "explanation": explanation}

    elif q_type == "coding":
        try:
            title = norm_row.get("title") or prompt
            description = norm_row.get("description") or prompt
            difficulty = norm_row.get("difficulty") or "Medium"
            hint = norm_row.get("hint") or ""
            constraints = _parse_coding_constraints(norm_row.get("constraints", ""))
            example_testcases = _parse_coding_examples(norm_row.get("example_testcases") or norm_row.get("examples") or "")
            method_def = _parse_method_definition(
                norm_row.get("method_definition", ""),
                starter_override=norm_row.get("starter_code", ""),
            )
            solution = norm_row.get("solution", "")
            input_testcases = _parse_input_testcases(
                norm_row.get("input_testcases") or norm_row.get("testcases") or "",
                method_def,
            )
            payload = validate_and_normalize_question_payload(
                "coding",
                {
                    "title": title,
                    "description": description,
                    "topic": topic,
                    "subtopic": (norm_row.get("subtopic") or norm_row.get("sub_topic") or "").strip(),
                    "difficulty": difficulty,
                    "hint": hint,
                    "constraints": constraints,
                    "example_testcases": example_testcases,
                    "method_definition": method_def,
                    "solution": solution,
                    "input_testcases": input_testcases,
                },
            )
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"Row {row_num}: {exc}") from exc

    else:  # true_false
        ans_raw = norm_row.get("correct_answer", "")
        parsed = _parse_bool(ans_raw, default=None)
        if parsed is None:
            raise ValueError(f"Row {row_num}: True/False correct_answer must be True or False (got '{ans_raw}').")
        payload = {"correct_answer": parsed, "explanation": explanation}

    return {
        "subject": subject.strip(),
        "topic": topic.strip(),
        "question_type": q_type,
        "prompt": prompt.strip(),
        "marks": marks,
        "is_practice": is_practice,
        "payload": payload,
    }


def _extract_docx_paragraphs_and_tables(content: bytes) -> Tuple[List[str], List[List[List[str]]]]:
    """Read word/document.xml using Python stdlib without extra dependencies."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid .docx file (corrupted archive).") from exc

    rel_images: Dict[str, str] = {}
    with zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid .docx file: missing word/document.xml.")
        xml_bytes = zf.read("word/document.xml")
        if "word/_rels/document.xml.rels" in zf.namelist():
            try:
                rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                for rel in rels_root:
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if not rid or not target:
                        continue
                    zip_path = target.lstrip("/")
                    if not zip_path.startswith("word/"):
                        zip_path = f"word/{zip_path}"
                    if zip_path in zf.namelist() and any(
                        zip_path.lower().endswith(ext)
                        for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
                    ):
                        mime, _ = mimetypes.guess_type(zip_path)
                        mime = mime or "image/png"
                        b64 = base64.b64encode(zf.read(zip_path)).decode("ascii")
                        rel_images[rid] = f"data:{mime};base64,{b64}"
            except ET.ParseError:
                pass

    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    r_embed_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    body = root.find("w:body", ns)
    if body is None:
        return [], []

    def _p_text(p_el: ET.Element) -> str:
        chunks: List[str] = []
        for node in p_el.iter():
            tag = node.tag.split("}")[-1]
            if tag == "t" and node.text:
                chunks.append(node.text)
            elif tag == "tab":
                chunks.append("    ")
            elif tag == "br":
                chunks.append("\n")
            elif tag == "blip":
                rid = node.attrib.get(r_embed_attr)
                if rid and rid in rel_images:
                    chunks.append(f"\n__DOCX_IMAGE__:{rel_images[rid]}\n")
        return "".join(chunks).rstrip()

    paragraphs: List[str] = []
    tables: List[List[List[str]]] = []

    for child in list(body):
        tag = child.tag.split("}")[-1]
        if tag == "p":
            txt = _p_text(child)
            paragraphs.append(txt)
        elif tag == "tbl":
            tbl_rows: List[List[str]] = []
            for tr in child.findall(".//w:tr", ns):
                row_cells: List[str] = []
                for tc in tr.findall("./w:tc", ns):
                    cell_lines = [_p_text(p) for p in tc.findall(".//w:p", ns)]
                    row_cells.append("\n".join(line for line in cell_lines if line != ""))
                if any(c.strip() for c in row_cells):
                    tbl_rows.append(row_cells)
            if tbl_rows:
                tables.append(tbl_rows)

    return paragraphs, tables


_DOCX_FIELD_ALIASES = {
    "question type": "question_type",
    "question_type": "question_type",
    "type": "question_type",
    "subject": "subject",
    "topic": "topic",
    "prompt": "prompt",
    "question": "prompt",
    "marks": "marks",
    "title": "title",
    "question title": "title",
    "difficulty": "difficulty",
    "description": "description",
    "question description": "description",
    "hint": "hint",
    "constraints": "constraints",
    "constraint": "constraints",
    "example testcases": "example_testcases",
    "example testcase": "example_testcases",
    "example_testcases": "example_testcases",
    "examples": "example_testcases",
    "method definition": "method_definition",
    "method_definition": "method_definition",
    "starter code": "starter_code",
    "starter_code": "starter_code",
    "solution": "solution",
    "input testcases": "input_testcases",
    "input testcase": "input_testcases",
    "input_testcases": "input_testcases",
    "testcases": "input_testcases",
    "options": "options",
    "option a": "option_a",
    "option b": "option_b",
    "option c": "option_c",
    "option d": "option_d",
    "option e": "option_e",
    "option f": "option_f",
    "correct answer": "correct_answer",
    "correct_answer": "correct_answer",
    "case sensitive": "case_sensitive",
    "case_sensitive": "case_sensitive",
    "match pairs": "match_pairs",
    "match_pairs": "match_pairs",
    "explanation": "explanation",
    "answer explanation": "explanation",
    "answer_explanation": "explanation",
    "is practice": "is_practice",
    "is_practice": "is_practice",
    "ispractice": "is_practice",
    "practice": "is_practice",
}


def _parse_docx_rows(content: bytes) -> List[Tuple[int, Dict[str, Any]]]:
    paragraphs, tables = _extract_docx_paragraphs_and_tables(content)
    rows_with_nums: List[Tuple[int, Dict[str, Any]]] = []

    # 1. Check structured tables first (rows where header has question_type / prompt / title)
    for tbl in tables:
        if len(tbl) < 2:
            continue
        headers = [_clean_cell(h) for h in tbl[0]]
        norm_headers = {h.lower().replace(" ", "_") for h in headers if h}
        if norm_headers & {"question_type", "type", "prompt", "title"}:
            for row_i, vals in enumerate(tbl[1:], start=2):
                row_dict = {
                    headers[col_i]: vals[col_i] if col_i < len(vals) else ""
                    for col_i in range(len(headers))
                    if headers[col_i]
                }
                if any(_clean_cell(v) for v in row_dict.values()):
                    rows_with_nums.append((row_i, row_dict))

    if rows_with_nums:
        return rows_with_nums

    # 2. Parse Key: Value question blocks delimited by "===" or "---"
    blocks: List[Dict[str, str]] = []
    current_block: Dict[str, str] = {}
    current_key: str | None = None
    in_code_fence = False

    def _flush_block() -> None:
        nonlocal current_block, current_key
        if any(v.strip() for v in current_block.values()):
            blocks.append(current_block)
        current_block = {}
        current_key = None

    for raw_line in paragraphs:
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue

        if not in_code_fence and re.match(r"^(?:===+|---+)$", stripped):
            _flush_block()
            continue

        if not in_code_fence and ":" in raw_line:
            candidate_key, rest_val = raw_line.split(":", 1)
            norm_key = candidate_key.strip().lower()
            mapped = _DOCX_FIELD_ALIASES.get(norm_key)
            if mapped:
                if mapped == "question_type" and current_block:
                    _flush_block()
                current_key = mapped
                current_block.setdefault(current_key, "")
                if rest_val.strip():
                    current_block[current_key] = (
                        f"{current_block[current_key]}\n{rest_val.strip()}".strip()
                        if current_block[current_key]
                        else rest_val.strip()
                    )
                continue

        if current_key is not None:
            prev = current_block.get(current_key, "")
            current_block[current_key] = f"{prev}\n{raw_line}" if prev else raw_line

    _flush_block()
    return [(idx, block) for idx, block in enumerate(blocks, start=1)]


def parse_questions_file(
    content: bytes,
    filename: str,
    default_subject: str = "General",
    default_topic: str = "General",
    default_is_practice: bool = True,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse an uploaded .csv, .xlsx, or .docx file into validated question dicts + error strings."""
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

    elif lower_name.endswith(".docx"):
        try:
            rows_with_nums = _parse_docx_rows(content)
        except ValueError as exc:
            return [], [str(exc)]
    else:
        return [], ["Unsupported file format. Please upload a .csv, .xlsx, or .docx file."]

    if not rows_with_nums:
        return [], ["No question rows found in the uploaded file."]

    parsed: List[Dict[str, Any]] = []
    errors: List[str] = []
    for row_num, row_dict in rows_with_nums:
        try:
            parsed.append(
                _parse_row_dict(
                    row_dict,
                    row_num,
                    default_subject,
                    default_topic,
                    default_is_practice=default_is_practice,
                )
            )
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
    header_fill = PatternFill(start_color="0284C7", end_color="0284C7", fill_type="solid")

    ws.append(TEMPLATE_HEADERS)
    for col_idx in range(1, len(TEMPLATE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill

    for row in SAMPLE_ROWS:
        ws.append(row)

    widths = {
        "A": 20, "B": 20, "C": 15, "D": 44, "E": 8,
        "F": 14, "G": 14, "H": 14, "I": 14, "J": 10, "K": 10,
        "L": 20, "M": 14, "N": 30, "O": 36, "P": 14, "Q": 22, "R": 12, "S": 44,
        "T": 32, "U": 32, "V": 44, "W": 44, "X": 38, "Y": 48, "Z": 48,
    }
    for col_letter, width in widths.items():
        ws.column_dimensions[col_letter].width = width

    inst = wb.create_sheet(title="Instructions")
    inst.append(["Column", "Required For", "Format / Notes"])
    for col_idx in range(1, 4):
        cell = inst.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill

    guide_rows = [
        ["subject", "Question Bank (optional in Quiz upload)", "Subject name for grouping (e.g., Computer Science, Java Coding)."],
        ["topic", "Question Bank (optional in Quiz upload)", "Topic name under the subject (e.g., Arrays & Hashing, Networking)."],
        ["question_type", "All", "One of: mcq, fillup, match, true_false, coding."],
        ["prompt", "All (optional if title is set for coding)", "Question statement. For fillup, use ___ to mark the blank."],
        ["marks", "All (default 1, coding default 10)", "Positive number (e.g., 1, 2, 10)."],
        ["option_a .. option_f", "mcq", "Fill 2 to 6 options starting from option_a."],
        ["correct_answer", "mcq, fillup, true_false", "MCQ: A-F, 1-6, or exact option text. Fillup: variants separated by '|'. True/False: True or False."],
        ["case_sensitive", "fillup (optional)", "true or false (defaults to false)."],
        ["match_pairs", "match", "2 to 8 pairs in 'Left=Right | Left2=Right2' format."],
        ["explanation", "mcq, fillup, match, true_false (optional)", "Optional answer explanation shown after answering or in results."],
        ["is_practice", "mcq, fillup, match, true_false (optional)", "true (default, visible on MCQ Practice + Quizzes) or false (strictly Quiz-only)."],
        ["title", "coding", "LeetCode problem title (e.g. Two Sum)."],
        ["difficulty", "coding (optional)", "Easy, Medium (default), or Hard."],
        ["description", "coding", "Full problem description shown to students."],
        ["hint", "coding (optional)", "Optional algorithmic hint."],
        ["constraints", "coding (optional)", "One constraint per line, separated by newlines or ';'."],
        ["example_testcases", "coding (optional)", "One per line: 'Input: ... | Output: ... | Explanation: ... | Image: https://...' (or JSON list with optional image)."],
        ["method_definition", "coding", "ANY valid Java type supported (no fixed list): e.g. 'int[] twoSum(int[] nums, int target) | comparison=unordered_int_array', 'List<List<String>> groupAnagrams(String[] strs) | comparison=unordered', 'List<List<Integer>> levelOrder(TreeNode root)', 'ListNode reverseList(ListNode head)', 'Map<String, List<String>> solve(char[][] grid)'. Comparison options: exact (default), unordered_int_array, unordered."],
        ["starter_code", "coding (optional)", "Student starter template; auto-generated from method_definition (including TreeNode/ListNode/Node header comments) if left blank."],
        ["solution", "coding", "Complete reference Java class solution."],
        ["input_testcases", "coding", "Sample: 'Sample 1 | nums=[2,7,11,15], target=9 | expected=[0,1] | sample=true'. Hidden (input only, expected auto-computed from solution): 'Hidden 1 | nums=[3,3], target=6 | sample=false'."],
        ["Type Formats (TreeNode, ListNode, Node, Nested Collections)", "coding reference", "TreeNode: level-order JSON array e.g. root=[3,9,20,null,null,15,7] | ListNode: linked values array e.g. head=[1,2,3,4,5] | Node (Graph): 1-indexed adjacency list e.g. node=[[2,4],[1,3],[2,4],[1,3]] | List<List<String>> / char[][]: quoted nested JSON arrays e.g. strs=[[\"eat\",\"tea\"]] or grid=[[\"a\",\"b\"]] | Map<K,V>: JSON object e.g. counts={\"a\":1} | Set<T>: JSON array e.g. [\"a\",\"b\"]."],
    ]
    for gr in guide_rows:
        inst.append(gr)
    inst.column_dimensions["A"].width = 24
    inst.column_dimensions["B"].width = 34
    inst.column_dimensions["C"].width = 82

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def build_sample_docx_bytes() -> bytes:
    """Build a valid Word (.docx) template with Coding (arrays, TreeNode, ListNode, List<List<String>>) + MCQ examples."""
    lines = [
        "Quiz Portal for Sai - Coding & Question Bulk Upload Template (.docx)",
        "Separate each question block with '===' on its own line.",
        "Optional Example Image -> Add '| Image: https://...' on an Example line, OR paste an image directly below an Example line in Word.",
        "Supported Java Types -> ANY Java return/parameter type works (primitives, String, char[][], List<T>, List<List<String>>, Set<T>, Map<K, V>, TreeNode, ListNode, Node, void).",
        "  * TreeNode format -> Level-order JSON array, e.g. root=[3,9,20,null,null,15,7]",
        "  * ListNode format -> Singly-linked values array, e.g. head=[1,2,3,4,5]",
        "  * Node (Graph) format -> 1-indexed adjacency list, e.g. node=[[2,4],[1,3],[2,4],[1,3]]",
        "  * List<List<String>> / char[][] / Map format -> Valid JSON, e.g. expected=[[\"bat\"],[\"nat\",\"tan\"]] or counts={\"a\":1}",
        "  * Comparison modes -> exact (default), unordered_int_array, unordered (for List<List<String>>, Sets, etc.)",
        "===",
        "Question Type: coding",
        "Subject: Java Coding",
        "Topic: Arrays & Hashing",
        "Marks: 10",
        "Title: Two Sum",
        "Difficulty: Easy",
        "Description:",
        "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.",
        "You may assume that each input would have exactly one solution, and you may not use the same element twice.",
        "Hint:",
        "Use a HashMap to track previously seen numbers and look up (target - nums[i]) in O(1) average time.",
        "Constraints:",
        "2 <= nums.length <= 10^4",
        "-10^9 <= nums[i] <= 10^9",
        "Only one valid answer exists.",
        "Example Testcases:",
        "Input: nums = [2, 7, 11, 15], target = 9 | Output: [0, 1] | Explanation: Because nums[0] + nums[1] == 9, we return [0, 1]. | Image: https://example.com/two-sum-example.png",
        "Input: nums = [3, 2, 4], target = 6 | Output: [1, 2] | Explanation: Because nums[1] + nums[2] == 6, we return [1, 2].",
        "Method Definition:",
        "int[] twoSum(int[] nums, int target) | comparison=unordered_int_array | class=Solution",
        "Starter Code:",
        "import java.util.*;",
        "",
        "class Solution {",
        "    public int[] twoSum(int[] nums, int target) {",
        "        return new int[0];",
        "    }",
        "}",
        "Solution:",
        "import java.util.*;",
        "",
        "class Solution {",
        "    public int[] twoSum(int[] nums, int target) {",
        "        Map<Integer, Integer> seen = new HashMap<>();",
        "        for (int i = 0; i < nums.length; i++) {",
        "            int need = target - nums[i];",
        "            if (seen.containsKey(need)) {",
        "                return new int[] { seen.get(need), i };",
        "            }",
        "            seen.put(nums[i], i);",
        "        }",
        "        return new int[0];",
        "    }",
        "}",
        "Input Testcases:",
        "Sample 1 | nums=[2,7,11,15], target=9 | expected=[0,1] | sample=true",
        "Sample 2 | nums=[3,2,4], target=6 | expected=[1,2] | sample=true",
        "Duplicates | nums=[3,3], target=6 | sample=false",
        "===",
        "Question Type: coding",
        "Subject: Java Coding",
        "Topic: Trees & BFS",
        "Marks: 15",
        "Title: Binary Tree Level Order Traversal",
        "Difficulty: Medium",
        "Description:",
        "Given the root of a binary tree, return the level order traversal of its nodes' values (from left to right, level by level).",
        "Hint:",
        "Use a Queue<TreeNode> to iterate one level at a time.",
        "Constraints:",
        "The number of nodes in the tree is in the range [0, 2000].",
        "-1000 <= Node.val <= 1000",
        "Example Testcases:",
        "Input: root = [3,9,20,null,null,15,7] | Output: [[3],[9,20],[15,7]] | Explanation: Root 3 is level 0; 9 and 20 form level 1; 15 and 7 form level 2.",
        "Method Definition:",
        "List<List<Integer>> levelOrder(TreeNode root) | comparison=exact | class=Solution",
        "Solution:",
        SAMPLE_LEVEL_ORDER_SOLUTION,
        "Input Testcases:",
        "Sample 1 | root=[3,9,20,null,null,15,7] | expected=[[3],[9,20],[15,7]] | sample=true",
        "Sample 2 | root=[1] | expected=[[1]] | sample=true",
        "Empty Tree | root=[] | sample=false",
        "===",
        "Question Type: coding",
        "Subject: Java Coding",
        "Topic: Linked List",
        "Marks: 10",
        "Title: Reverse Linked List",
        "Difficulty: Easy",
        "Description:",
        "Given the head of a singly linked list, reverse the list, and return the reversed list.",
        "Constraints:",
        "The number of nodes in the list is in the range [0, 5000].",
        "Example Testcases:",
        "Input: head = [1,2,3,4,5] | Output: [5,4,3,2,1] | Explanation: Linked list links are reversed.",
        "Method Definition:",
        "ListNode reverseList(ListNode head) | comparison=exact | class=Solution",
        "Solution:",
        SAMPLE_REVERSE_LIST_SOLUTION,
        "Input Testcases:",
        "Sample 1 | head=[1,2,3,4,5] | expected=[5,4,3,2,1] | sample=true",
        "Sample 2 | head=[1,2] | expected=[2,1] | sample=true",
        "Empty List | head=[] | sample=false",
        "===",
        "Question Type: coding",
        "Subject: Java Coding",
        "Topic: Strings & Hashing",
        "Marks: 15",
        "Title: Group Anagrams",
        "Difficulty: Medium",
        "Description:",
        "Given an array of strings strs, group the anagrams together. You can return the answer in any order.",
        "Constraints:",
        "1 <= strs.length <= 10^4",
        "0 <= strs[i].length <= 100",
        "Example Testcases:",
        'Input: strs = ["eat","tea","tan","ate","nat","bat"] | Output: [["bat"],["nat","tan"],["ate","eat","tea"]] | Explanation: Anagrams share the same sorted characters.',
        "Method Definition:",
        "List<List<String>> groupAnagrams(String[] strs) | comparison=unordered | class=Solution",
        "Solution:",
        SAMPLE_GROUP_ANAGRAMS_SOLUTION,
        "Input Testcases:",
        'Sample 1 | strs=["eat","tea","tan","ate","nat","bat"] | expected=[["bat"],["nat","tan"],["ate","eat","tea"]] | sample=true',
        'Single Empty | strs=[""] | expected=[[""]] | sample=true',
        'Two Singles | strs=["a","b"] | sample=false',
        "===",
        "Question Type: mcq",
        "Subject: Java Fundamentals",
        "Topic: OOP",
        "Marks: 2",
        "Prompt: Which keyword is used to inherit a class in Java?",
        "Option A: implements",
        "Option B: extends",
        "Option C: super",
        "Option D: import",
        "Correct Answer: B",
        "Explanation: The extends keyword allows a Java class to inherit from a superclass.",
        "Is Practice: true",
    ]

    paragraphs_xml = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(line)}</w:t></w:r></w:p>'
        for line in lines
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{paragraphs_xml}<w:sectPr/></w:body>"
        "</w:document>"
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )

    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()
