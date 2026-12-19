import re

# Comprehensive Unicode emoji & pictograph stripping (preserves standard text, punctuation, math, code symbols)
_EMOJI_RE = re.compile(
    "["
    "\U0001F1E6-\U0001F1FF"  # Regional indicator flags
    "\U0001F300-\U0001F5FF"  # Misc symbols & pictographs
    "\U0001F600-\U0001F64F"  # Emoticons
    "\U0001F680-\U0001F6FF"  # Transport & map symbols
    "\U0001F700-\U0001F77F"  # Alchemical symbols
    "\U0001F780-\U0001F7FF"  # Geometric shapes extended
    "\U0001F800-\U0001F8FF"  # Supplemental arrows-C
    "\U0001F900-\U0001F9FF"  # Supplemental symbols & pictographs
    "\U0001FA00-\U0001FAFF"  # Chess, symbols & pictographs ext-A
    "\u2600-\u26FF"          # Misc symbols (sun, star, flame-like, etc.)
    "\u2700-\u27BF"          # Dingbats
    "\uFE0E-\uFE0F"          # Variation selectors
    "\u200D"                 # Zero-width joiner
    "\u20E3"                 # Combining enclosing keycap
    "]+",
    flags=re.UNICODE,
)

# Common text emoticons outside code blocks
_EMOTICON_RE = re.compile(
    r"(?:(?<=\s)|^)(?:[:;=8][\-^']?[)D(\]pPoO/\\|]+|<3+|\^\^|\^_\^)(?=\s|[.,!?]|$)"
)

_ROBOTIC_PHRASES_RE = re.compile(
    r"(?i)\b(?:"
    r"as an ai(?: language model)?[, ]*|"
    r"i am an ai(?: language model| assistant)?[, .]*|"
    r"i'm an ai(?: language model| assistant)?[, .]*|"
    r"i am here to assist you[, .]*|"
    r"as a large language model[, ]*|"
    r"as an artificial intelligence[, ]*"
    r")"
)


def strip_emojis(text: str) -> str:
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", text)
    # Collapse leftover double spaces created by removal (preserve newlines & indentation)
    cleaned = re.sub(r"[^\S\n]{2,}", " ", cleaned)
    return cleaned


def strip_emoticons_outside_code(text: str) -> str:
    if not text:
        return ""
    # Split on fenced code blocks ```...``` so code is untouched
    parts = re.split(r"(```[\s\S]*?```)", text)
    out = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
        else:
            inline_parts = re.split(r"(`[^`\n]*`)", part)
            for j, seg in enumerate(inline_parts):
                if j % 2 == 1:
                    out.append(seg)
                else:
                    out.append(_EMOTICON_RE.sub("", seg))
    return "".join(out)


def sanitize_singaari_text(text: str, max_length: int = 1800) -> str:
    """Enforce zero emojis, zero emoticons, zero robotic phrases, and safe length."""
    if not text:
        return ""
    cleaned = strip_emojis(str(text))
    cleaned = strip_emoticons_outside_code(cleaned)
    cleaned = _ROBOTIC_PHRASES_RE.sub("", cleaned)
    # Tidy spacing left before punctuation
    cleaned = re.sub(r"[ \t]+([.,!?])", r"\1", cleaned)
    cleaned = re.sub(r"[^\S\n]{2,}", " ", cleaned)
    cleaned = cleaned.strip()
    if max_length and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rsplit(" ", 1)[0].strip()
    return cleaned


ALLOWED_EMOTIONS = {
    "neutral",
    "happy",
    "welcoming",
    "curious",
    "listening",
    "thinking",
    "explaining",
    "encouraging",
    "proud",
    "cheering",
    "celebrating",
    "concerned",
    "comforting",
    "reassuring",
    "surprised",
    "sleepy",
    "focused",
    "relieved",
    "playful",
    "apologetic",
    "shy",
}

_EMOTION_TAG_RE = re.compile(r"^\s*\[emotion\s*:\s*([a-zA-Z_\-]+)\s*\]\s*", re.IGNORECASE)


def extract_emotion_tag(text: str) -> tuple[str | None, str]:
    """Extract and strip a leading [emotion:...] tag validated against ALLOWED_EMOTIONS."""
    if not text:
        return None, ""
    m = _EMOTION_TAG_RE.match(text)
    if not m:
        return None, text
    raw_name = m.group(1).strip().lower().replace("-", "_")
    emotion = raw_name if raw_name in ALLOWED_EMOTIONS else None
    return emotion, text[m.end():]


def contains_emoji(text: str) -> bool:
    return bool(_EMOJI_RE.search(text or ""))
