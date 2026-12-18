from pathlib import Path
from typing import Dict, Optional

PROMPT_PATH = Path(__file__).with_name("singaari_system_prompt.txt")

LANGUAGE_INSTRUCTIONS = {
    "en": (
        "Reply in simple, warm, neutral English suitable for non-native speakers. "
        "Keep it short, conversational, and friendly. Never use emojis or emoticons."
    ),
    "ta": (
        "Reply in natural Tanglish, which is Tamil written STRICTLY in English/Latin letters (A-Z) "
        "mixed with English technical words, the way a friendly Tamil college senior speaks. "
        "NEVER output Tamil Unicode script characters. "
        "Use respectful neutral address ('neenga') by default; do not assume the student's gender. "
        "Keep code, keywords, error messages, and button names in English. "
        "Example flavour: 'Vaanga, start pannalaam.', 'Semma progress, ippadiye continue pannunga.', "
        "'Error vandhuchu na bayapadadheenga, athu oru hint dhaan.' Never use emojis or emoticons."
    ),
}


def load_system_prompt_template() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_singaari_system_prompt(
    language: str = "en",
    context: Optional[Dict] = None,
    memory_summary: str = "",
) -> str:
    lang_key = "ta" if language in ("ta", "tanglish") else "en"
    lang_instruction = LANGUAGE_INSTRUCTIONS[lang_key]

    ctx = context or {}
    lines = []
    if ctx.get("first_name"):
        lines.append(f"- Student preferred name: {ctx['first_name']}")
    if ctx.get("current_page"):
        lines.append(f"- Current page: {ctx['current_page']}")
    if ctx.get("time_of_day"):
        lines.append(f"- Time of day: {ctx['time_of_day']}")
    if ctx.get("goal_summary"):
        lines.append(f"- Today's goal & progress: {ctx['goal_summary']}")
    if ctx.get("streak_days") is not None:
        lines.append(f"- Current streak: {ctx['streak_days']} day(s)")
    if ctx.get("mood"):
        lines.append(f"- Student mood today: {ctx['mood']}")
    if ctx.get("problem_title") or ctx.get("problem_statement"):
        ptype = (ctx.get("problem_type") or ctx.get("code_language") or "coding").upper()
        lines.append(f"- Active practice problem ({ptype}): {ctx.get('problem_title') or 'Untitled'}")
        if ctx.get("problem_topic"):
            lines.append(f"- Problem topic: {ctx['problem_topic']}")
        if ctx.get("problem_statement"):
            lines.append(f"- Problem statement:\n{str(ctx['problem_statement'])[:2200]}")
        if ctx.get("schema_summary"):
            lines.append(f"- Schema / method signature:\n{str(ctx['schema_summary'])[:1500]}")
        lines.append(
            "- IMPORTANT: Base ALL hints strictly on this active problem above. "
            "Do NOT invent another problem, table, or language."
        )
    if ctx.get("attached_code"):
        code_lang = ctx.get("code_language") or "text"
        snippet = str(ctx["attached_code"])[:2500]
        lines.append(f"- Student shared this {code_lang} code:\n```{code_lang}\n{snippet}\n```")
    if ctx.get("last_error"):
        lines.append(f"- Last error message: {str(ctx['last_error'])[:800]}")

    context_block = "\n".join(lines) if lines else "- No extra context provided."
    memory_block = memory_summary.strip() if memory_summary and memory_summary.strip() else "None yet."

    template = load_system_prompt_template()
    return (
        template
        .replace("{{LANGUAGE_INSTRUCTION}}", lang_instruction)
        .replace("{{CONTEXT_BLOCK}}", context_block)
        .replace("{{MEMORY_SUMMARY}}", memory_block)
    )
