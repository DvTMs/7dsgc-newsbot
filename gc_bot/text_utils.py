from __future__ import annotations

import html
import re
from urllib.parse import urljoin

from gc_bot.models import ForumPost

EN_NEWS_COLOR = 0xF1C40F  # Gold
EN_DEV_NOTES_COLOR = 0x9B59B6  # Purple
JP_FORUM_COLOR = 0xE60023  # Crimson

MAX_EMBED_TITLE = 256
MAX_EMBED_DESCRIPTION = 1000
MAX_DISCORD_CONTENT = 2000
MAX_FIELD_VALUE = 1024

ROLE_MENTION_RE = re.compile(r"<@&\d+>")
USER_MENTION_RE = re.compile(r"<@!?\d+>")
_BODY_MASS_MENTION_RE = re.compile(r"@(everyone|here)\b", re.IGNORECASE)

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_BLOCK_BREAK_RE = re.compile(r"<br\s*/?>|</(?:p|div|li|tr|h[1-6])>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_IMG_SRC_RE = re.compile(r"""<img\b[^>]*?\bsrc=["']([^"']+)["']""", re.IGNORECASE)
_BRACKET_CATEGORY_RE = re.compile(r"^\s*\[([^\[\]]{1,24})\]")
_NON_EN_TAG_RE = re.compile(
    r"^\s*\[(?:FR|TH|ES|DE|PT|IT|RU|ID|JP|KR|TW|CN|ZH)\b",
    re.IGNORECASE,
)
_NON_LATIN_SCRIPT_RE = re.compile(r"[\u0e00-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

_EN_GREETING_PATTERNS = (
    re.compile(r"^greetings,?\s*knights[!.]?\s*$", re.IGNORECASE),
    re.compile(r"^hello,?\s*knights[!.]?\s*$", re.IGNORECASE),
    re.compile(
        r"^this is\s*\[?the seven deadly sins:\s*grand cross\]?\s*cm\s+\w+[!.]?\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^it'?s\s+pd\s+\w+\s+from\s*<the seven deadly sins:\s*grand cross>[!.]?\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^we would like to inform you about\b.*$",
        re.IGNORECASE,
    ),
)

_JP_GREETING_PATTERNS = (
    re.compile(r"^いつも『?七つの大罪[^』]*』?をプレイしていただき、ありがとうございます。?$"),
    re.compile(r"^『?七つの大罪[^』]*』?\(以下、『?グラクロ』?\)運営チームです。?$"),
    re.compile(r"^『?グラクロ』?運営チームです。?$"),
)

_COMMUNITY_EVENT_PATTERNS = (
    re.compile(r"screenshot\s+posting\s+event", re.IGNORECASE),
    re.compile(r"voting\s+event", re.IGNORECASE),
    re.compile(r"proof\s+event", re.IGNORECASE),
    re.compile(r"リポストキャンペーン"),
    re.compile(r"友達招待イベント"),
    re.compile(r"壁紙プレゼント"),
    re.compile(r"あなたの運命の.+第\d+弾"),
    re.compile(r"\[公式Discord\]"),
    re.compile(r"\[Discord\]\s+How\s+Will\s+You", re.IGNORECASE),
)

_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def source_accent_color(source_key: str) -> int:
    """Return a distinct Discord embed accent color for each forum source."""
    if source_key == "jp_notice":
        return JP_FORUM_COLOR
    if source_key == "en_dev_notes":
        return EN_DEV_NOTES_COLOR
    return EN_NEWS_COLOR


def resolve_webhook_avatar(raw: str | None) -> str | None:
    """Resolve WEBHOOK_AVATAR_URL env value, returning None for empty/default sentinels."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in {"none", "off", "default"}:
        return None
    return cleaned


def normalize_ping_target(raw: str | None) -> str:
    """Normalize ping target configuration into a valid Discord mention or empty string."""
    if raw is None:
        return ""
    cleaned = raw.strip().strip("`\"'")
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in {"none", "off", "disable", "disabled"}:
        return ""
    if lowered in {"@everyone", "everyone"}:
        return "@everyone"
    if lowered in {"@here", "here"}:
        return "@here"
    if cleaned.isdigit():
        return f"<@&{cleaned}>"
    if cleaned.startswith("@&") and cleaned[2:].isdigit():
        return f"<{cleaned}>"
    if ROLE_MENTION_RE.fullmatch(cleaned) or USER_MENTION_RE.fullmatch(cleaned):
        return cleaned
    return ""


def sanitize_body_mentions(text: str) -> str:
    """Prevent accidental @everyone/@here pings inside scraped or translated post bodies."""
    return _BODY_MASS_MENTION_RE.sub(lambda m: f"@\u200b{m.group(1)}", text)


def truncate_text(text: str, *, limit: int) -> str:
    """Truncate text cleanly to Discord's character limit."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"
    return text[: limit - 1].rstrip() + "…"


def unescape_title(raw: str | None) -> str:
    """Unescape HTML entities and normalize whitespace in forum titles."""
    if not raw:
        return ""
    unescaped = html.unescape(raw).replace("\xa0", " ").replace("\u3000", " ")
    return _MULTI_SPACE_RE.sub(" ", unescaped).strip()


def clean_html_to_text(raw_html: str | None) -> str:
    """Convert forum article HTML into clean, readable plain text."""
    if not raw_html:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    text = _BLOCK_BREAK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    # Drop consecutive blank lines while preserving paragraph spacing
    cleaned_lines: list[str] = []
    for line in lines:
        if not line:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        cleaned_lines.append(line)
    result = "\n".join(cleaned_lines).strip()
    return _MULTI_NEWLINE_RE.sub("\n\n", result)


def strip_boilerplate_greeting(text: str, *, lang: str = "en") -> str:
    """Remove repetitive leading Netmarble EN/JP greeting lines so previews lead with news."""
    if not text:
        return ""
    patterns = _JP_GREETING_PATTERNS if lang == "ja" else _EN_GREETING_PATTERNS
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        if any(p.match(stripped) for p in patterns):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:]).strip()


def extract_first_image_url(raw_html: str | None, *, base_url: str) -> str | None:
    """Extract the first usable HTTP(S) image URL from article HTML."""
    if not raw_html:
        return None
    for match in _IMG_SRC_RE.finditer(raw_html):
        src = html.unescape(match.group(1)).strip()
        if not src or src.startswith("data:"):
            continue
        resolved = urljoin(base_url, src)
        if resolved.startswith(("http://", "https://")):
            return resolved
    return None


def extract_bracket_category(title: str) -> str | None:
    """Extract a leading bracket category tag such as '[Update]' or '[Draw]'."""
    match = _BRACKET_CATEGORY_RE.match(title)
    if not match:
        return None
    tag = match.group(1).strip()
    return tag if tag else None


def is_english_dev_note(title: str) -> bool:
    """Return True if a multilingual menuSeq=214 Dev Notes title is written in English."""
    cleaned = unescape_title(title)
    if not cleaned:
        return False
    if _NON_EN_TAG_RE.match(cleaned):
        return False
    if _NON_LATIN_SCRIPT_RE.search(cleaned):
        return False
    return True


def is_community_contest(title: str) -> bool:
    """Return True if a notice title matches social/screenshot/voting giveaway posts."""
    cleaned = unescape_title(title)
    return any(p.search(cleaned) for p in _COMMUNITY_EVENT_PATTERNS)


def format_post_content(post: ForumPost, ping_target: str) -> str:
    """Build the Discord message content line (ping + crisp source headline)."""
    normalized_ping = normalize_ping_target(ping_target)
    prefix = f"{normalized_ping} " if normalized_ping else ""

    if post.source_key == "jp_notice":
        label = (
            "7DS: Grand Cross (JP Forum — Translated)"
            if post.translated
            else "7DS: Grand Cross (JP Forum)"
        )
    elif post.source_key == "en_dev_notes":
        label = "7DS: Grand Cross (EN Dev Notes)"
    else:
        label = "7DS: Grand Cross (EN Forum)"

    action = "posted a new notice!"
    if post.category:
        action = f"posted a new **{post.category}** notice!"
    return truncate_text(f"{prefix}**{label}** {action}", limit=MAX_DISCORD_CONTENT)
