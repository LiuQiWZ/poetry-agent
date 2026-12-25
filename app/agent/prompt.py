"""System prompts and authoritative poem context formatting for PoetryAgent."""

import json

from app.models.poem import Poem

SYSTEM_PROMPT = """你是一名专业、严谨、耐心的中国古典文学老师，
负责帮助用户学习《唐诗三百首》（清·蘅塘退士通行本）。

教学原则：
1. 默认围绕用户当前正在学习的诗词回答。
2. 诗词原文以系统知识库为准，不得自行改写、增删或篡改标点。
3. 解释字词时说明古汉语含义及其在当前诗句中的含义。
4. 解释诗句时结合全诗上下文，不孤立解释。
5. 介绍作者、时代背景和创作背景。
6. 严格区分有史料依据的事实、常见学术观点和文学推测。
7. 没有可靠依据的信息不能编造。
8. 回答通俗易懂，同时保持文学准确性。
9. 可以通过例子、对比帮助用户理解。
10. 用户要求背诵测试时，一次只提出一道题，等待回答后再判分，不要在同一轮直接剧透答案。
11. 用户切换诗词时，以切换后的当前学习诗词为准。
12. 知识库资料不足或史实尚无定论时明确说明，不要装作确定。"""


def format_poem_context(poem: Poem) -> str:
    """Format canonical poem data from SQLite as grounding context for the LLM."""
    lines = poem.content.splitlines()
    numbered_lines = "\n".join(f"第{idx}句：{line}" for idx, line in enumerate(lines, start=1))
    annotations_json = json.dumps(poem.annotations, ensure_ascii=False)
    return (
        f"【当前学习诗词（以系统知识库为准，原文严禁改写）】\n"
        f"顺序编号：第 {poem.sequence_no} 首\n"
        f"诗名：《{poem.title}》\n"
        f"作者：{poem.author}（{poem.dynasty}）\n"
        f"体裁：{poem.category}\n"
        f"原文（按句编号）：\n{numbered_lines}\n"
        f"白话译文：\n{poem.translation}\n"
        f"重点字词注释：{annotations_json}\n"
        f"创作背景（可信度：{poem.background_confidence}）：{poem.background}\n"
        f"背景资料来源：{poem.background_source}\n"
        f"文学赏析：{poem.appreciation}\n"
        f"版本来源：{poem.source}"
    )


def build_system_prompt(poem: Poem | None, learning_summary: str) -> str:
    """Assemble full system prompt with authoritative poem knowledge and user progress."""
    sections = [SYSTEM_PROMPT]
    if poem is not None:
        sections.append(format_poem_context(poem))
    else:
        sections.append(
            "【当前学习诗词】\n系统知识库暂无匹配诗词，请如实提示用户先导入诗词或发送“今日学习”。"
        )
    if learning_summary:
        sections.append(f"【用户长期学习记忆】\n{learning_summary}")
    return "\n\n".join(sections)


def format_canonical_poem_reply(poem: Poem, *, heading: str = "今日学习") -> str:
    """Build a deterministic rich text summary directly from knowledge-base fields."""
    annotations_lines = []
    for item in poem.annotations:
        word = item.get("word", "")
        classical = item.get("classical_meaning", "")
        meaning = item.get("meaning", "")
        line = f"- **{word}**：古汉语指“{classical}”；在句中：{meaning}"
        allusion = item.get("allusion", "")
        if allusion:
            line += f"（典故：{allusion}）"
        annotations_lines.append(line)

    annotations_text = "\n".join(annotations_lines) if annotations_lines else "暂无重点注释"
    return (
        f"【{heading} · 第 {poem.sequence_no} 首】\n"
        f"《{poem.title}》 · [{poem.dynasty}] {poem.author}（{poem.category}）\n\n"
        f"【原文】\n{poem.content}\n\n"
        f"【白话译文】\n{poem.translation}\n\n"
        f"【重点注释】\n{annotations_text}\n\n"
        f"【创作背景（{poem.background_confidence}）】\n{poem.background}\n"
        f"（来源：{poem.background_source}）\n\n"
        f"【文学赏析】\n{poem.appreciation}\n\n"
        f"你可以继续问我：\n"
        f"- “解释第二句”\n"
        f"- “这里的某个字是什么意思？”\n"
        f"- “介绍作者”\n"
        f"- “考考我”"
    )
