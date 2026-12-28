"""CLI script to export curated Tang poetry entries to Markdown for quality review."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for knowledge-base review export."""
    parser = argparse.ArgumentParser(
        description="Export poems from data/poems.json into a Markdown checklist for human verification."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=Path("data/poems.json"),
        help="Input poems JSON path (default: data/poems.json)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("logs/poems_review_checklist.md"),
        help="Output Markdown path (default: logs/poems_review_checklist.md)",
    )
    parser.add_argument(
        "--start",
        type=int,
        default=1,
        help="Starting sequence_no inclusive (default: 1)",
    )
    parser.add_argument(
        "--end",
        type=int,
        default=30,
        help="Ending sequence_no inclusive (default: 30; set 0 for no upper bound)",
    )
    parser.add_argument(
        "--confidence",
        type=str,
        default="",
        help="Optional filter on background.confidence (e.g. 史实 / 常见说法 / 尚无定论)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional max number of poems to export (0 = unlimited within range)",
    )
    return parser.parse_args(argv)


def filter_poems_for_review(
    poems: list[dict[str, Any]],
    *,
    start: int = 1,
    end: int = 30,
    confidence: str = "",
    limit: int = 0,
) -> list[dict[str, Any]]:
    """Filter poems by sequence_no range, optional confidence, and optional limit."""
    selected: list[dict[str, Any]] = []
    conf_filter = confidence.strip()
    for item in sorted(poems, key=lambda p: int(p.get("sequence_no", 0))):
        seq = int(item.get("sequence_no", 0))
        if seq < start:
            continue
        if end > 0 and seq > end:
            continue
        bg = item.get("background") or {}
        if conf_filter and str(bg.get("confidence", "")).strip() != conf_filter:
            continue
        selected.append(item)
        if limit > 0 and len(selected) >= limit:
            break
    return selected


def render_poems_review_markdown(
    poems: list[dict[str, Any]],
    *,
    source_path: Path,
    start: int,
    end: int,
    confidence: str = "",
) -> str:
    """Render selected poems as a structured Markdown review checklist."""
    range_desc = f"{start}..{end if end > 0 else 'end'}"
    conf_desc = confidence.strip() or "全部"
    lines = [
        "# 《唐诗三百首》知识库人工抽检清单",
        "",
        f"- 源文件：`{source_path}`",
        f"- 序号范围：`{range_desc}`",
        f"- 可信度筛选：`{conf_desc}`",
        f"- 导出篇数：**{len(poems)}** 首",
        "",
        "> 校对说明：核对原文用字/标点、注释、`background.confidence` 与 `source` 后，",
        "> 修改 `data/poems.json` 并执行 `python scripts/import_poems.py --update` 无损同步到 SQLite。",
        "",
    ]

    for item in poems:
        seq = item.get("sequence_no")
        title = item.get("title", "")
        author = item.get("author", "")
        dynasty = item.get("dynasty", "")
        category = item.get("category", "")
        content_lines = item.get("content") or []
        content_text = (
            "\n".join(f"> {ln}" for ln in content_lines)
            if isinstance(content_lines, list)
            else str(content_lines)
        )
        translation = item.get("translation", "")
        annotations = item.get("annotations") or []
        bg = item.get("background") or {}
        bg_conf = bg.get("confidence", "")
        bg_text = bg.get("text", "")
        bg_source = bg.get("source", "")
        appreciation = item.get("appreciation", "")
        source = item.get("source", "")

        lines.extend(
            [
                f"## {seq}. 《{title}》 · [{dynasty}] {author}（{category}）",
                "",
                "- [ ] 原文与底本核对无误",
                f"- [ ] 背景可信度标注合理（当前：`{bg_conf}`）",
                "- [ ] 译文、注释与出处核对无误",
                "",
                "**原文**",
                content_text,
                "",
                f"**白话译文**：{translation}",
                "",
                "**重点注释**：",
            ]
        )
        if annotations:
            for ann in annotations:
                word = ann.get("word", "")
                classical = ann.get("classical_meaning", "")
                meaning = ann.get("meaning", "")
                ctx = ann.get("context", "")
                allusion = ann.get("allusion", "")
                entry = f"- `{word}`（“{ctx}”）：古汉语“{classical}”；句中：{meaning}"
                if allusion:
                    entry += f"；典故：{allusion}"
                lines.append(entry)
        else:
            lines.append("- （暂无注释）")

        lines.extend(
            [
                "",
                f"**创作背景（{bg_conf}）**：{bg_text}",
                f"- 背景来源：{bg_source}",
                f"- **文学赏析**：{appreciation}",
                f"- **版本出处**：{source}",
                "",
                "---",
                "",
            ]
        )

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Export filtered poems to Markdown checklist."""
    args = parse_args(argv)
    if not args.file.exists():
        print(f"Error: file not found: {args.file}", file=sys.stderr)
        return 1

    try:
        raw_data = json.loads(args.file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {args.file}: {exc}", file=sys.stderr)
        return 1

    if not isinstance(raw_data, list):
        print("Error: poems JSON root must be a list.", file=sys.stderr)
        return 1

    selected = filter_poems_for_review(
        raw_data,
        start=args.start,
        end=args.end,
        confidence=args.confidence,
        limit=args.limit,
    )
    markdown = render_poems_review_markdown(
        selected,
        source_path=args.file,
        start=args.start,
        end=args.end,
        confidence=args.confidence,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(markdown, encoding="utf-8")
    print(f"Exported {len(selected)} poems for review to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
