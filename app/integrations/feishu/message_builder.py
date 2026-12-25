"""Helpers for parsing Feishu incoming messages and building length-safe outbound payloads."""

import json
import re

DEFAULT_MAX_TEXT_CHUNK_CHARS = 3000
_AT_MENTION_RE = re.compile(r"@_user_\d+\s*")


def extract_text_from_event_content(raw_content: str | None) -> str:
    """Extract clean user text from Feishu text message JSON payload."""
    if not raw_content:
        return ""
    try:
        parsed = json.loads(raw_content)
        if isinstance(parsed, dict):
            text = str(parsed.get("text", ""))
        else:
            text = str(raw_content)
    except json.JSONDecodeError:
        text = raw_content

    cleaned = _AT_MENTION_RE.sub("", text).strip()
    return cleaned


def split_text_chunks(
    text: str, *, max_chars: int = DEFAULT_MAX_TEXT_CHUNK_CHARS
) -> list[str]:
    """Split long replies cleanly on line boundaries to respect Feishu message size limits."""
    normalized = text.strip()
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in normalized.splitlines():
        line_len = len(line)
        # Hard-slice a single ultra-long line if needed.
        if line_len > max_chars:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_len = 0
            for start in range(0, line_len, max_chars):
                chunks.append(line[start : start + max_chars])
            continue

        added_len = line_len + (1 if current_lines else 0)
        if current_len + added_len > max_chars:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = line_len
        else:
            current_lines.append(line)
            current_len += added_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


def build_text_content(text: str) -> str:
    """Serialize a Feishu text message content JSON string."""
    return json.dumps({"text": text}, ensure_ascii=False)


def build_interactive_card_content(
    *,
    title: str,
    markdown_body: str,
    header_template: str = "indigo",
) -> str:
    """Serialize a Feishu interactive card JSON string (shared foundation for Stage 5)."""
    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": header_template,
        },
        "elements": [
            {
                "tag": "markdown",
                "content": markdown_body,
            }
        ],
    }
    return json.dumps(card, ensure_ascii=False)
