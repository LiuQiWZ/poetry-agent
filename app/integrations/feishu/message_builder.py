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


def _format_due_reviews_text(due_reviews: list[dict[str, Any]] | None) -> str:
    if not due_reviews:
        return ""
    lines = ["八、今日到期复习提醒"]
    for item in due_reviews[:5]:
        lines.append(
            f"- 《{item['title']}》（{item['author']} · 计划日期：{item['review_date']}）"
        )
    if len(due_reviews) > 5:
        lines.append(f"- 另有 {len(due_reviews) - 5} 首到期，发送“复习列表”查看全部")
    lines.append("可复制发送：切换到《诗名》 或 复习列表")
    return "\n".join(lines)


def _format_due_reviews_markdown(due_reviews: list[dict[str, Any]] | None) -> str:
    if not due_reviews:
        return ""
    lines = [f"**八、今日到期复习提醒（共 {len(due_reviews)} 首）**"]
    for item in due_reviews[:5]:
        lines.append(
            f"- 《{item['title']}》（{item['author']} · 计划 `{item['review_date']}`）"
        )
    if len(due_reviews) > 5:
        lines.append(f"- 另有 {len(due_reviews) - 5} 首待复习，发送 `复习列表` 查看全部")
    lines.append("快捷引导：发送 `切换到《诗名》` 后发送 `考考我` 开始巩固。")
    return "\n".join(lines)


def build_daily_poem_fallback_text(
    poem: Any, *, due_reviews: list[dict[str, Any]] | None = None
) -> str:
    """Build plain-text Rich daily lesson containing all 8 required modules."""
    annotations_text = _format_annotations_markdown(poem.annotations).replace("**", "")
    parts = [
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
        f"可发送：“解释第二句”“某个字是什么意思”“介绍作者”“朗读这首诗”“李白专题”“对比《静夜思》和《望月怀远》”“考考我”“跳过这首”“再来一首”“设置每天推送 2 首”“帮助”"
    ]
    due_section = _format_due_reviews_text(due_reviews)
    if due_section:
        parts.append(due_section)
    parts.append(f"（底本来源：{poem.source}）")
    return "\n\n".join(parts)


def build_daily_poem_card(
    poem: Any, *, due_reviews: list[dict[str, Any]] | None = None
) -> str:
    """Build a Feishu interactive card with all 8 Rich learning modules from KB."""
    annotations_md = _format_annotations_markdown(poem.annotations)
    quoted_poem = "\n".join(f"> {line}" for line in poem.content.splitlines())
    elements: list[dict[str, Any]] = [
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
                "**七、试试这样对我说（可复制发送）**\n"
                "`解释第二句` · `某个字是什么意思` · `介绍作者` · `朗读这首诗`\n"
                "`李白专题` · `对比《静夜思》和《春晓》` · `考考我` · `提示一下` · `换一题`\n"
                "`跳过这首` · `再来一首` · `设置每天推送 2 首` · `我的学习计划` · `帮助`"
            ),
        },
    ]

    due_md = _format_due_reviews_markdown(due_reviews)
    if due_md:
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": due_md})

    elements.append(
        {
            "tag": "note",
            "elements": [
                {"tag": "plain_text", "content": f"知识库来源：{poem.source}"}
            ],
        }
    )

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
        "elements": elements,
    }
    return json.dumps(card, ensure_ascii=False)


def build_weekly_report_fallback_text(report: Any) -> str:
    """Build plain-text fallback for weekly learning report push."""
    return str(report.report_text)


def build_weekly_report_card(report: Any) -> str:
    """Build a Feishu interactive card for the weekly learning report."""
    focus_lines = []
    for item in report.focus_reviews:
        due_tag = "已到期" if item.is_due else f"计划 {item.review_date.isoformat()}"
        focus_lines.append(
            f"- 《{item.title}》（{item.author} · {due_tag} · 掌握度 {item.mastery_level}/5）"
        )
    focus_md = (
        "\n".join(focus_lines)
        if focus_lines
        else "- 本周复习节奏很好，暂无待复习重点篇目！"
    )

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {
                "tag": "plain_text",
                "content": f"每周唐诗学习报告（{report.week_start_date.isoformat()} ~ {report.week_end_date.isoformat()}）",
            },
            "subtitle": {
                "tag": "plain_text",
                "content": f"连续学习打卡 {report.current_streak_days} 天 · 累计已背 {report.memorized_count} 首",
            },
            "template": "turquoise",
        },
        "elements": [
            {
                "tag": "markdown",
                "content": (
                    "**本周学习概览**\n"
                    f"- 连续打卡：**{report.current_streak_days} 天**（历史最长：{report.longest_streak_days} 天）\n"
                    f"- 本周新学/接触：**{report.new_studied_count} 首**\n"
                    f"- 本周完成篇目：**{report.completed_count} 首**（累计已背：{report.memorized_count} 首）\n"
                    f"- 本周背诵测试：**{report.quiz_total} 次**，通过 **{report.quiz_passed} 次**"
                    f"（通过率 **{report.quiz_pass_rate:.1f}%**）\n"
                    f"- 本周完成复习：**{report.review_completed_count} 次**\n"
                    f"- 当前待复习：**{report.pending_review_count} 首**（已到期：**{report.due_review_count} 首**）"
                ),
            },
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": f"**待复习重点推荐**\n{focus_md}",
            },
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    "**快捷指令（可复制发送）**\n"
                    "`复习列表` · `切换到《诗名》` · `考考我` · `我的进度` · `学习周报`"
                ),
            },
        ],
    }
    return json.dumps(card, ensure_ascii=False)
