"""Helpers for parsing Feishu incoming messages and building length-safe outbound payloads."""

import json
import re
from typing import Any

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


def _format_annotations_markdown(annotations: list[dict[str, Any]]) -> str:
    if not annotations:
        return "- 暂无重点注释"
    lines: list[str] = []
    for item in annotations:
        word = item.get("word", "")
        classical = item.get("classical_meaning", "")
        meaning = item.get("meaning", "")
        context = item.get("context", "")
        allusion = item.get("allusion", "")
        entry = f"- **{word}**（“{context}”）：古汉语指“{classical}”；句中义：{meaning}"
        if allusion:
            entry += f"；典故：{allusion}"
        lines.append(entry)
    return "\n".join(lines)


def build_daily_poem_fallback_text(poem: Any) -> str:
    """Build plain-text Rich daily lesson containing all 8 required modules."""
    annotations_text = _format_annotations_markdown(poem.annotations).replace("**", "")
    return (
        f"【每日唐诗 · 第 {poem.sequence_no} 首】\n"
        f"《{poem.title}》 · [{poem.dynasty}] {poem.author}（{poem.category}）\n\n"
        f"一、诗词原文\n{poem.content}\n\n"
        f"二、白话译文\n{poem.translation}\n\n"
        f"三、重点字词注释\n{annotations_text}\n\n"
        f"四、创作背景（可信度：{poem.background_confidence}）\n"
        f"{poem.background}\n资料来源：{poem.background_source}\n\n"
        f"五、文学赏析\n{poem.appreciation}\n\n"
        f"六、今日学习建议\n"
        f"1. 朗读原文 3 遍，注意韵脚与节奏\n"
        f"2. 对照注释理解重点古汉语字词\n"
        f"3. 尝试遮住原文进行背诵\n"
        f"4. 随时发消息向 AI 老师提问或测试\n\n"
        f"七、交互提示\n"
        f"可发送：“解释第二句”“某个字是什么意思”“介绍作者”“考考我”\n"
        f"（底本来源：{poem.source}）"
    )


def build_daily_poem_card(poem: Any) -> str:
    """Build a Feishu interactive card with all 8 Rich learning modules from KB."""
    annotations_md = _format_annotations_markdown(poem.annotations)
    quoted_poem = "\n".join(f"> {line}" for line in poem.content.splitlines())
    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {
                "tag": "plain_text",
                "content": f"每日唐诗 · 第 {poem.sequence_no} 首《{poem.title}》",
            },
            "subtitle": {
                "tag": "plain_text",
                "content": f"[{poem.dynasty}] {poem.author} · {poem.category}",
            },
            "template": "indigo",
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**一、诗词原文**\n{quoted_poem}",
            },
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": f"**二、白话译文**\n{poem.translation}",
            },
            {
                "tag": "markdown",
                "content": f"**三、重点字词注释**\n{annotations_md}",
            },
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    f"**四、创作背景（{poem.background_confidence}）**\n"
                    f"{poem.background}\n\n*来源：{poem.background_source}*"
                ),
            },
            {
                "tag": "markdown",
                "content": f"**五、文学赏析**\n{poem.appreciation}",
            },
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    "**六、今日学习建议**\n"
                    "- 熟读原文，体会格律与停顿\n"
                    "- 结合诗句理解重点古汉语词汇\n"
                    "- 尝试合上消息背诵全诗\n"
                    "- 有疑问随时向 AI 老师提问\n\n"
                    "**七、试试这样对我说**\n"
                    "`解释第二句` · `某个字是什么意思` · `介绍作者` · `考考我`"
                ),
            },
            {
                "tag": "note",
                "elements": [
                    {"tag": "plain_text", "content": f"知识库来源：{poem.source}"}
                ],
            },
        ],
    }
    return json.dumps(card, ensure_ascii=False)
