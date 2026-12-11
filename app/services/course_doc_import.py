import base64
import io
import mimetypes
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from app.schemas.courses import ContentBlockSchema
from app.services.bulk_import import _docx_p_xml, _docx_table_xml

SUPPORTED_DOC_BLOCK_TYPES = {
    "heading",
    "paragraph",
    "definition",
    "callout",
    "image",
    "code",
    "table",
    "accordion",
    "example",
    "interview_qa",
    "diagram",
    "formula",
    "video",
    "references",
}

SKIPPED_QUESTION_BANK_TYPES = {"quiz", "practice_task", "coding", "sql", "mcq"}

_DOC_BLOCK_TYPE_ALIASES = {
    "heading": "heading",
    "h1": "heading",
    "h2": "heading",
    "h3": "heading",
    "paragraph": "paragraph",
    "text": "paragraph",
    "rich_text": "paragraph",
    "definition": "definition",
    "callout": "callout",
    "note": "callout",
    "tip": "callout",
    "warning": "callout",
    "important": "callout",
    "image": "image",
    "img": "image",
    "code": "code",
    "code_editor": "code",
    "table": "table",
    "accordion": "accordion",
    "faq": "accordion",
    "example": "example",
    "examples": "example",
    "interview_qa": "interview_qa",
    "interview": "interview_qa",
    "interview_q&a": "interview_qa",
    "interview_question": "interview_qa",
    "diagram": "diagram",
    "flowchart": "diagram",
    "architecture": "diagram",
    "formula": "formula",
    "math": "formula",
    "video": "video",
    "video_lesson": "video",
    "references": "references",
    "reference": "references",
    "links": "references",
    "quiz": "quiz",
    "practice_task": "practice_task",
    "practice": "practice_task",
    "coding": "coding",
    "program": "practice_task",
}

_BLOCK_FIELD_ALIASES = {
    "block type": "block_type",
    "block_type": "block_type",
    "type": "block_type",
    "level": "level",
    "heading level": "level",
    "heading_level": "level",
    "text": "text",
    "content": "text",
    "body": "text",
    "term": "term",
    "concept": "term",
    "definition": "definition",
    "key point": "key_point",
    "key_point": "key_point",
    "takeaway": "key_point",
    "variant": "variant",
    "callout type": "variant",
    "title": "title",
    "caption": "caption",
    "alt": "alt",
    "alt text": "alt",
    "src": "src",
    "image url": "src",
    "image_url": "src",
    "url": "url",
    "video url": "url",
    "video_url": "url",
    "language": "language",
    "lang": "language",
    "filename": "filename",
    "file": "filename",
    "code": "code",
    "snippet": "code",
    "headers": "headers",
    "columns": "headers",
    "rows": "rows",
    "items": "items",
    "qa": "items",
    "input": "input",
    "output": "output",
    "explanation": "explanation",
    "question": "question",
    "answer": "answer",
    "difficulty": "difficulty",
    "diagram type": "diagram_type",
    "diagram_type": "diagram_type",
    "direction": "direction",
    "nodes": "nodes",
    "edges": "edges",
    "expression": "expression",
    "formula": "expression",
    "description": "description",
    "duration": "duration",
}

_VALID_DIAGRAM_SHAPES = {"start_end", "process", "decision", "service", "database"}


def _new_block_id(block_type: str) -> str:
    return f"{block_type}_{uuid.uuid4().hex[:10]}"


def _extract_docx_stream_events(content: bytes) -> List[Tuple[str, Any]]:
    """Read a .docx ZIP in exact body order into ('text', line) and ('table', rows) events."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid .docx file (not a readable Word ZIP archive).") from exc

    with zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid .docx file: missing word/document.xml.")
        xml_bytes = zf.read("word/document.xml")

        rel_images: Dict[str, str] = {}
        rels_name = "word/_rels/document.xml.rels"
        if rels_name in zf.namelist():
            try:
                rels_root = ET.fromstring(zf.read(rels_name))
                for rel in rels_root:
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "").lstrip("/")
                    zip_path = target if target.startswith("word/") else f"word/{target}"
                    if (
                        rid
                        and "image" in (rel.attrib.get("Type", "") or "").lower()
                        and zip_path in zf.namelist()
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
        return []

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

    events: List[Tuple[str, Any]] = []
    for child in list(body):
        tag = child.tag.split("}")[-1]
        if tag == "p":
            txt = _p_text(child)
            for subline in txt.split("\n"):
                events.append(("text", subline))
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
                events.append(("table", tbl_rows))
    return events


def _extract_image_marker(text: str) -> Tuple[Optional[str], str]:
    """Pull __DOCX_IMAGE__ data URI if present, returning (src, remaining_text)."""
    match = re.search(r"__DOCX_IMAGE__:(data:[^ \r\n]+)", text or "")
    if not match:
        return None, text
    src = match.group(1).strip()
    cleaned = re.sub(r"__DOCX_IMAGE__:data:[^ \r\n]+", "", text or "").strip()
    return src, cleaned


def _split_pipes(line: str) -> List[str]:
    return [part.strip() for part in line.split("|")]


def _build_content_block(
    fields: Dict[str, str],
    inline_tables: List[List[List[str]]],
    block_idx: int,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    raw_type = (fields.get("block_type") or "").strip().lower().replace("-", "_").replace(" ", "_")
    btype = _DOC_BLOCK_TYPE_ALIASES.get(raw_type, raw_type)

    if not btype:
        return None, f"Block #{block_idx}: skipped because 'Block Type' is missing."

    if btype in SKIPPED_QUESTION_BANK_TYPES:
        return (
            None,
            f"Block #{block_idx} ('{btype}'): skipped — attach Quiz and Coding/Practice tasks from Question Bank in the Course Editor.",
        )

    if btype not in SUPPORTED_DOC_BLOCK_TYPES:
        return None, f"Block #{block_idx}: unsupported Block Type '{raw_type}'."

    if btype == "heading":
        lvl_raw = (fields.get("level") or "").strip().lower()
        if raw_type in {"h1", "h2", "h3"} and not lvl_raw:
            lvl_raw = raw_type
        level = lvl_raw if lvl_raw in {"h1", "h2", "h3"} else "h2"
        text = (fields.get("text") or fields.get("title") or "").strip()
        if not text:
            return None, f"Block #{block_idx} (heading): skipped because 'Text' is empty."
        data = {"level": level, "text": text}

    elif btype == "paragraph":
        text = (fields.get("text") or fields.get("description") or "").strip()
        if not text:
            return None, f"Block #{block_idx} (paragraph): skipped because 'Text' is empty."
        data = {"text": text}

    elif btype == "definition":
        term = (fields.get("term") or fields.get("title") or "").strip()
        definition = (fields.get("definition") or fields.get("text") or fields.get("description") or "").strip()
        key_point = (fields.get("key_point") or "").strip()
        if not term and not definition:
            return None, f"Block #{block_idx} (definition): requires 'Term' and 'Definition'."
        data = {"term": term or "Definition", "definition": definition, "key_point": key_point}

    elif btype == "callout":
        variant = (fields.get("variant") or "").strip().lower()
        if raw_type in {"note", "tip", "warning", "important"} and not variant:
            variant = raw_type
        if variant not in {"note", "tip", "important", "warning"}:
            variant = "note"
        title = (fields.get("title") or variant.title()).strip()
        text = (fields.get("text") or fields.get("description") or "").strip()
        if not text and not title:
            return None, f"Block #{block_idx} (callout): requires 'Text'."
        data = {"variant": variant, "title": title, "text": text}

    elif btype == "image":
        raw_src = (fields.get("src") or fields.get("url") or fields.get("text") or "").strip()
        embedded_src, rem = _extract_image_marker(raw_src)
        src = embedded_src or rem.strip()
        caption = (fields.get("caption") or fields.get("title") or "").strip()
        alt = (fields.get("alt") or caption or "Lesson figure").strip()
        if not src:
            return None, f"Block #{block_idx} (image): provide an image URL in 'Src' or paste an image inside the block."
        data = {"src": src, "caption": caption, "alt": alt}

    elif btype == "code":
        language = (fields.get("language") or "java").strip().lower()
        filename = (fields.get("filename") or "").strip()
        code = (fields.get("code") or fields.get("text") or "").strip("\r\n")
        if not code:
            return None, f"Block #{block_idx} (code): 'Code' content is empty."
        data = {"language": language, "filename": filename, "code": code}

    elif btype == "table":
        title = (fields.get("title") or "").strip()
        if inline_tables:
            tbl = inline_tables[0]
            headers = [h.strip() for h in tbl[0]]
            rows = [[c.strip() for c in r] for r in tbl[1:]]
        else:
            raw_headers = (fields.get("headers") or "").strip()
            headers = [h for h in _split_pipes(raw_headers) if h] if raw_headers else []
            raw_rows = (fields.get("rows") or fields.get("text") or "").splitlines()
            rows = [
                _split_pipes(ln)
                for ln in raw_rows
                if ln.strip()
            ]
            if not headers and rows:
                headers = rows[0]
                rows = rows[1:]
        if not headers:
            return None, f"Block #{block_idx} (table): provide a Word table or 'Headers' + 'Rows'."
        norm_rows = [
            [r[i] if i < len(r) else "" for i in range(len(headers))]
            for r in rows
        ] or [["" for _ in headers]]
        data = {"title": title, "headers": headers, "rows": norm_rows}

    elif btype == "accordion":
        title = (fields.get("title") or "").strip()
        items_raw = (fields.get("items") or fields.get("text") or "").splitlines()
        parsed_items: List[Dict[str, str]] = []
        cur_q: Optional[str] = None
        cur_a: List[str] = []

        def _flush_qa() -> None:
            nonlocal cur_q, cur_a
            if cur_q is not None:
                parsed_items.append({"question": cur_q.strip(), "answer": "\n".join(cur_a).strip()})
            cur_q = None
            cur_a = []

        for ln in items_raw:
            s = ln.strip()
            if not s:
                continue
            if "|" in s and (s.lower().startswith("q:") or s.lower().startswith("question:") or not cur_q):
                parts = [p.strip() for p in s.split("|", 1)]
                q_part = re.sub(r"^(?:q|question)\s*:\s*", "", parts[0], flags=re.I).strip()
                a_part = re.sub(r"^(?:a|answer)\s*:\s*", "", parts[1], flags=re.I).strip() if len(parts) > 1 else ""
                if q_part:
                    _flush_qa()
                    parsed_items.append({"question": q_part, "answer": a_part})
                    continue
            if re.match(r"^(?:q|question)\s*:", s, flags=re.I):
                _flush_qa()
                cur_q = re.sub(r"^(?:q|question)\s*:\s*", "", s, flags=re.I)
            elif re.match(r"^(?:a|answer)\s*:", s, flags=re.I) and cur_q is not None:
                cur_a.append(re.sub(r"^(?:a|answer)\s*:\s*", "", s, flags=re.I))
            elif cur_q is not None:
                cur_a.append(s)

        _flush_qa()
        if not parsed_items and fields.get("question"):
            parsed_items.append(
                {"question": fields["question"].strip(), "answer": (fields.get("answer") or "").strip()}
            )
        if not parsed_items:
            return None, f"Block #{block_idx} (accordion): add items as 'Q: ... | A: ...' under 'Items:'."
        data = {"title": title, "items": parsed_items}

    elif btype == "example":
        title = (fields.get("title") or "Example").strip()
        inp = (fields.get("input") or "").strip()
        out = (fields.get("output") or "").strip()
        exp = (fields.get("explanation") or fields.get("text") or "").strip()
        if not inp and not out and not exp:
            return None, f"Block #{block_idx} (example): requires 'Input', 'Output', or 'Explanation'."
        data = {"title": title, "input": inp, "output": out, "explanation": exp}

    elif btype == "interview_qa":
        question = (fields.get("question") or fields.get("title") or "").strip()
        answer = (fields.get("answer") or fields.get("text") or "").strip()
        diff_raw = (fields.get("difficulty") or "Medium").strip().title()
        difficulty = diff_raw if diff_raw in {"Easy", "Medium", "Hard"} else "Medium"
        if not question:
            return None, f"Block #{block_idx} (interview_qa): requires 'Question'."
        data = {"question": question, "answer": answer, "difficulty": difficulty}

    elif btype == "diagram":
        d_type = (fields.get("diagram_type") or "flowchart").strip().lower()
        diagram_type = d_type if d_type in {"flowchart", "architecture"} else "flowchart"
        dir_raw = (fields.get("direction") or "LR").strip().upper()
        direction = dir_raw if dir_raw in {"LR", "TB"} else "LR"
        title = (fields.get("title") or "Flowchart / Architecture").strip()

        nodes: List[Dict[str, str]] = []
        for idx, ln in enumerate((fields.get("nodes") or "").splitlines(), start=1):
            s = ln.strip()
            if not s:
                continue
            parts = _split_pipes(s)
            if len(parts) == 1:
                nodes.append({"id": f"n{idx}", "label": parts[0], "shape": "process"})
            elif len(parts) == 2:
                shape = parts[1].lower() if parts[1].lower() in _VALID_DIAGRAM_SHAPES else "process"
                nid = parts[0] if shape != "process" or " " not in parts[0] else f"n{idx}"
                lbl = parts[1] if nid == parts[0] and parts[1].lower() not in _VALID_DIAGRAM_SHAPES else parts[0]
                nodes.append({"id": nid, "label": lbl, "shape": shape})
            else:
                shape = parts[2].lower() if parts[2].lower() in _VALID_DIAGRAM_SHAPES else "process"
                nodes.append({"id": parts[0] or f"n{idx}", "label": parts[1], "shape": shape})

        edges: List[Dict[str, str]] = []
        for ln in (fields.get("edges") or "").splitlines():
            s = ln.strip()
            if not s:
                continue
            arrow_match = re.match(r"^([^|\->]+?)\s*->\s*([^|]+?)(?:\s*\|\s*(.*))?$", s)
            if arrow_match:
                edges.append(
                    {
                        "from": arrow_match.group(1).strip(),
                        "to": arrow_match.group(2).strip(),
                        "label": (arrow_match.group(3) or "").strip(),
                    }
                )
            else:
                parts = _split_pipes(s)
                if len(parts) >= 2:
                    edges.append(
                        {
                            "from": parts[0],
                            "to": parts[1],
                            "label": parts[2] if len(parts) >= 3 else "",
                        }
                    )

        if not nodes:
            return None, f"Block #{block_idx} (diagram): requires at least one line under 'Nodes:'."
        data = {
            "diagram_type": diagram_type,
            "direction": direction,
            "title": title,
            "nodes": nodes,
            "edges": edges,
        }

    elif btype == "formula":
        title = (fields.get("title") or "Formula").strip()
        expression = (fields.get("expression") or fields.get("text") or "").strip()
        description = (fields.get("description") or "").strip()
        if not expression:
            return None, f"Block #{block_idx} (formula): requires 'Expression'."
        data = {"title": title, "expression": expression, "description": description}

    elif btype == "video":
        url = (fields.get("url") or fields.get("src") or "").strip()
        title = (fields.get("title") or "Video Lesson").strip()
        duration = (fields.get("duration") or "").strip()
        description = (fields.get("description") or fields.get("text") or "").strip()
        if not url:
            return None, f"Block #{block_idx} (video): requires 'Url'."
        data = {"url": url, "title": title, "duration": duration, "description": description}

    elif btype == "references":
        title = (fields.get("title") or "References & Further Reading").strip()
        items: List[Dict[str, str]] = []
        for ln in (fields.get("items") or fields.get("text") or "").splitlines():
            s = ln.strip()
            if not s:
                continue
            parts = _split_pipes(s)
            items.append(
                {
                    "title": parts[0] if len(parts) > 0 else "",
                    "url": parts[1] if len(parts) > 1 else "",
                    "source": parts[2] if len(parts) > 2 else "",
                    "note": parts[3] if len(parts) > 3 else "",
                }
            )
        items = [it for it in items if it["title"] or it["url"]]
        if not items:
            return None, f"Block #{block_idx} (references): add items as 'Title | URL | Source | Note' under 'Items:'."
        data = {"title": title, "items": items}

    validated = ContentBlockSchema(id=_new_block_id(btype), type=btype, data=data)
    return validated.model_dump(), None


def _parse_structured_events(events: List[Tuple[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    blocks: List[Dict[str, Any]] = []
    warnings: List[str] = []

    current_fields: Dict[str, str] = {}
    current_tables: List[List[List[str]]] = []
    current_key: Optional[str] = None
    in_code_fence = False
    started_blocks = False

    def _flush() -> None:
        nonlocal current_fields, current_tables, current_key
        if not current_fields and not current_tables:
            return
        if not current_fields and current_tables:
            current_tables = []
            current_key = None
            return
        blk, warn = _build_content_block(current_fields, current_tables, len(blocks) + len(warnings) + 1)
        if blk:
            blocks.append(blk)
        if warn:
            warnings.append(warn)
        current_fields = {}
        current_tables = []
        current_key = None

    for kind, payload in events:
        if kind == "table":
            # Only attach Word tables inside an explicit Block Type section (skip template reference guide table)
            if started_blocks and current_fields:
                current_tables.append(payload)
            continue

        raw_line = str(payload)
        stripped = raw_line.strip()

        if stripped.startswith("```"):
            if in_code_fence or current_key in {"code", "text"}:
                in_code_fence = not in_code_fence
                continue

        if not in_code_fence and re.match(r"^(?:===+|---+)$", stripped):
            _flush()
            started_blocks = True
            continue

        # Allow Block Type: to open blocks even without leading ===
        if not in_code_fence and ":" in raw_line:
            candidate_key, rest_val = raw_line.split(":", 1)
            norm_key = candidate_key.strip().lower()
            mapped = _BLOCK_FIELD_ALIASES.get(norm_key)
            if mapped == "block_type":
                if current_fields:
                    _flush()
                started_blocks = True
                current_key = mapped
                current_fields[mapped] = rest_val.strip()
                continue
            if mapped and started_blocks:
                current_key = mapped
                current_fields.setdefault(mapped, "")
                if rest_val.strip():
                    prev = current_fields[mapped]
                    current_fields[mapped] = f"{prev}\n{rest_val.strip()}" if prev else rest_val.strip()
                continue

        if started_blocks and current_key is not None:
            prev = current_fields.get(current_key, "")
            current_fields[current_key] = f"{prev}\n{raw_line}" if prev else raw_line

    _flush()
    return blocks, warnings


def _parse_unstructured_fallback(events: List[Tuple[str, Any]]) -> List[Dict[str, Any]]:
    """Fallback when document has no === / Block Type markers: parse Markdown headings, paragraphs, tables, images."""
    blocks: List[Dict[str, Any]] = []
    para_buf: List[str] = []
    code_buf: List[str] = []
    in_code = False
    code_lang = "java"

    def _flush_para() -> None:
        nonlocal para_buf
        txt = "\n".join(para_buf).strip()
        para_buf = []
        if txt:
            blocks.append(ContentBlockSchema(id=_new_block_id("paragraph"), type="paragraph", data={"text": txt}).model_dump())

    for kind, payload in events:
        if kind == "table":
            _flush_para()
            if payload:
                headers = [c.strip() for c in payload[0]]
                rows = [[c.strip() for c in r] for r in payload[1:]] or [["" for _ in headers]]
                blocks.append(
                    ContentBlockSchema(
                        id=_new_block_id("table"),
                        type="table",
                        data={"title": "", "headers": headers, "rows": rows},
                    ).model_dump()
                )
            continue

        raw_line = str(payload)
        stripped = raw_line.strip()

        if stripped.startswith("```"):
            if not in_code:
                _flush_para()
                in_code = True
                code_lang = stripped[3:].strip().lower() or "java"
                code_buf = []
            else:
                blocks.append(
                    ContentBlockSchema(
                        id=_new_block_id("code"),
                        type="code",
                        data={"language": code_lang, "filename": "", "code": "\n".join(code_buf)},
                    ).model_dump()
                )
                in_code = False
                code_buf = []
            continue

        if in_code:
            code_buf.append(raw_line)
            continue

        img_src, cleaned = _extract_image_marker(raw_line)
        if img_src:
            _flush_para()
            blocks.append(
                ContentBlockSchema(
                    id=_new_block_id("image"),
                    type="image",
                    data={"src": img_src, "caption": cleaned, "alt": cleaned or "Figure"},
                ).model_dump()
            )
            if not cleaned:
                continue

        h_match = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if h_match:
            _flush_para()
            lvl = f"h{len(h_match.group(1))}"
            blocks.append(
                ContentBlockSchema(
                    id=_new_block_id("heading"),
                    type="heading",
                    data={"level": lvl, "text": h_match.group(2).strip()},
                ).model_dump()
            )
            continue

        if not stripped:
            _flush_para()
        else:
            para_buf.append(raw_line)

    _flush_para()
    return blocks


def parse_content_blocks_document(content: bytes, filename: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse a .docx, .md, or .txt document into validated LMS content blocks."""
    lower = (filename or "").lower()
    if lower.endswith(".docx"):
        events = _extract_docx_stream_events(content)
    elif lower.endswith(".md") or lower.endswith(".txt"):
        text = content.decode("utf-8-sig", errors="replace")
        events = [("text", ln) for ln in text.splitlines()]
    else:
        raise ValueError("Unsupported file format. Please upload a .docx, .md, or .txt document.")

    has_markers = any(
        kind == "text"
        and (
            re.match(r"^(?:===+|---+)$", str(payload).strip())
            or re.match(r"^(?:block[_\s]?type|type)\s*:", str(payload).strip(), flags=re.I)
        )
        for kind, payload in events
    )

    if has_markers:
        return _parse_structured_events(events)

    return _parse_unstructured_fallback(events), []


def build_course_blocks_sample_docx_bytes() -> bytes:
    """Build a styled Word (.docx) template covering all 14 lesson content block types (excluding quiz & practice_task)."""
    intro_lines = [
        "Quiz Portal for Sai - Course Content Blocks Document Upload Template (.docx)",
        "1. Structure: Separate each content block below with '===' on its own line and start with 'Block Type: <type>'.",
        "2. Scope: Covers all 14 lesson content blocks. Leave Quiz and Coding Practice tasks out of this doc — attach those directly from your Question Bank inside the Course Builder.",
        "3. Images & Tables: For Image blocks you may paste an image URL in 'Src:' OR paste an image directly inside the block. For Table blocks you may write Headers/Rows OR drop in a native Word table.",
        "4. Everything above the first '===' guide table is documentation only and is automatically ignored on upload.",
    ]

    ref_rows = [
        ["heading", "Level (h1/h2/h3), Text", "Section heading banner"],
        ["paragraph", "Text (multi-line Markdown: **bold**, *italic*, `code`, - bullets)", "Rich narrative text"],
        ["definition", "Term, Definition, Key Point", "Highlighted concept card"],
        ["callout", "Variant (note/tip/important/warning), Title, Text", "Attention callout banner"],
        ["image", "Src (URL or pasted Word image), Caption, Alt", "Figure card with zoomable caption"],
        ["code", "Language (java/python/sql/js...), Filename, Code", "Syntax-highlighted code block"],
        ["table", "Title, Headers (|), Rows (|) OR native Word Table", "Structured comparison grid"],
        ["accordion", "Title, Items (Q: question | A: answer per line)", "Collapsible FAQ / deep-dives"],
        ["example", "Title, Input, Output, Explanation", "Worked input/output trace"],
        ["interview_qa", "Difficulty (Easy/Medium/Hard), Question, Answer", "Expandable interview card"],
        ["diagram", "Diagram Type (flowchart/architecture), Direction (LR/TB), Title, Nodes, Edges", "Interactive SVG diagram"],
        ["formula", "Title, Expression (KaTeX), Description", "Mathematical expression block"],
        ["video", "Title, Url (YouTube/Vimeo/Drive/MP4), Duration, Description", "Embedded video lesson"],
        ["references", "Title, Items (Title | URL | Source | Note per line)", "Further reading citations"],
    ]

    body_elements: List[str] = [
        _docx_p_xml(intro_lines[0], bold=True, color="0369A1", size_half_pt=28),
        *[_docx_p_xml(ln, size_half_pt=19) for ln in intro_lines[1:]],
        _docx_p_xml("", size_half_pt=16),
        _docx_table_xml(["Block Type", "Supported Fields", "Rendered Output"], ref_rows),
        _docx_p_xml("", size_half_pt=18),
        _docx_p_xml(
            "Sample Content Blocks (Edit or add blocks below — keep '===' between blocks)",
            bold=True,
            color="0F172A",
            size_half_pt=24,
        ),
    ]

    sample_lines = [
        "===",
        "Block Type: heading",
        "Level: h1",
        "Text: Module 1: Binary Search & Divide and Conquer",
        "===",
        "Block Type: paragraph",
        "Text:",
        "**Binary Search** locates a target inside a *monotonic or sorted* collection in `O(log n)` time.",
        "- Always verify the search space is sorted before applying standard binary search.",
        "- Prefer `low + (high - low) / 2` to prevent integer overflow.",
        "===",
        "Block Type: definition",
        "Term: Search Space Invariant",
        "Definition: At every iteration of binary search, if the target exists in the array, it must lie within the closed interval [low, high].",
        "Key Point: Shrinking an invalid half preserves correctness and guarantees logarithmic termination.",
        "===",
        "Block Type: callout",
        "Variant: tip",
        "Title: Avoid Midpoint Overflow",
        "Text: Write int mid = low + (high - low) / 2; instead of (low + high) / 2 when indices can exceed 2^30.",
        "===",
        "Block Type: image",
        "Src: https://placehold.co/900x360/e0f2fe/0369a1?text=Binary+Search+Halving+Step",
        "Caption: Each comparison discards half of the remaining search range.",
        "Alt: Diagram illustrating midpoint halving during binary search",
        "===",
        "Block Type: code",
        "Language: java",
        "Filename: BinarySearch.java",
        "Code:",
        "class Solution {",
        "    public int search(int[] nums, int target) {",
        "        int low = 0, high = nums.length - 1;",
        "        while (low <= high) {",
        "            int mid = low + (high - low) / 2;",
        "            if (nums[mid] == target) return mid;",
        "            if (nums[mid] < target) low = mid + 1;",
        "            else high = mid - 1;",
        "        }",
        "        return -1;",
        "    }",
        "}",
        "===",
        "Block Type: table",
        "Title: Linear Search vs Binary Search Complexity",
        "Headers: Algorithm | Best Case | Average Case | Worst Case | Space",
        "Rows:",
        "Linear Search | O(1) | O(n) | O(n) | O(1)",
        "Binary Search (Iterative) | O(1) | O(log n) | O(log n) | O(1)",
        "Binary Search (Recursive) | O(1) | O(log n) | O(log n) | O(log n)",
        "===",
        "Block Type: accordion",
        "Title: Common Edge Cases & FAQs",
        "Items:",
        "Q: When should I use low < high instead of low <= high? | A: Use low <= high when searching for an exact element, and low < high when converging to a boundary or lower bound.",
        "Q: Does Binary Search work on Linked Lists in O(log n)? | A: No. Random access is O(n) on linked lists, so jumping to mid takes linear time.",
        "===",
        "Block Type: example",
        "Title: Example 1: Searching Sorted Array",
        "Input: nums = [-1, 0, 3, 5, 9, 12], target = 9",
        "Output: 4",
        "Explanation: Step 1 checks mid=2 (3 < 9) -> search [3..5]. Step 2 checks mid=4 (9 == 9) -> return index 4.",
        "===",
        "Block Type: interview_qa",
        "Difficulty: Medium",
        "Question: How do you adapt Binary Search to find the first occurrence of a duplicate element?",
        "Answer: When nums[mid] == target, record ans = mid and continue searching the left half by setting high = mid - 1 instead of returning immediately.",
        "===",
        "Block Type: diagram",
        "Diagram Type: flowchart",
        "Direction: LR",
        "Title: Binary Search Decision Flow",
        "Nodes:",
        "n1 | Start [low..high] | start_end",
        "n2 | Compute mid | process",
        "n3 | Compare nums[mid] | decision",
        "n4 | Return Index | database",
        "Edges:",
        "n1 -> n2 | While low <= high",
        "n2 -> n3 | Check target",
        "n3 -> n4 | Equal",
        "===",
        "Block Type: formula",
        "Title: Binary Search Recurrence Relation",
        "Expression: T(n) = T(n/2) + O(1) \\implies O(\\log n)",
        "Description: Recurrence shrinks problem size by half with constant work per step.",
        "===",
        "Block Type: video",
        "Title: Binary Search Intuition & Pitfalls Walkthrough",
        "Url: https://www.youtube.com/watch?v=fDKIpRe8GW4",
        "Duration: 10:15",
        "Description: Visual walkthrough covering boundary conditions and overflow-safe midpoints.",
        "===",
        "Block Type: references",
        "Title: Further Reading & Official Docs",
        "Items:",
        "Java Arrays.binarySearch() Javadoc | https://docs.oracle.com/en/java/javase/17/docs/api/java.base/java/util/Arrays.html | Oracle Docs | Standard library implementation",
        "Binary Search Algorithm Overview | https://cp-algorithms.com/num_methods/binary_search.html | CP-Algorithms | Deep dive into predicate binary search",
    ]

    expanded = [sub for ln in sample_lines for sub in ln.split("\n")]
    body_elements.extend(_docx_p_xml(line) for line in expanded)

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_elements)}<w:sectPr/></w:body>"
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
