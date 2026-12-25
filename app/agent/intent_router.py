"""Two-tier intent router: deterministic commands first, natural language to LLM."""

import re
from dataclasses import dataclass, field


@dataclass(slots=True)
class RouteResult:
    """Routing decision indicating deterministic execution or LLM handling."""

    intent: str
    handler_type: str  # "deterministic" | "llm"
    params: dict[str, str] = field(default_factory=dict)


class IntentRouter:
    """Routes explicit commands to services directly and free-form queries to PoetryAgent LLM."""

    _SWITCH_BRACKET_RE = re.compile(
        r"^(?:切换到|切换|学习|看)\s*《([^》]+)》[？?。！!]*$"
    )
    _SWITCH_PLAIN_RE = re.compile(r"^切换到\s*(.+?)[？?。！!]*$")
    _TODAY_PATTERNS = frozenset(
        {
            "今日学习",
            "今天学习",
            "今天学什么",
            "今天学习哪首诗",
            "今天学哪首诗",
            "今日诗词",
        }
    )
    _PREVIEW_NEXT_PATTERNS = frozenset({"下一首", "查看下一首", "预览下一首"})
    _PROGRESS_PATTERNS = frozenset({"我的进度", "学习进度", "学习统计"})
    _REVIEW_PATTERNS = frozenset({"复习列表", "待复习", "待复习列表"})
    _PAUSE_PATTERNS = frozenset({"暂停推送", "关闭推送"})
    _RESUME_PATTERNS = frozenset({"恢复推送", "开启推送"})
    _CANCEL_QUIZ_PATTERNS = frozenset({"退出测试", "取消测试", "结束测试", "不考了"})
    _TODAY_QUIZ_KEYWORDS = ("今日背诵", "今天背诵")
    _QUIZ_KEYWORDS = ("考考我", "背诵测试", "诗句填空", "上下句接龙", "全文默写", "出题", "默写")

    @staticmethod
    def _extract_quiz_mode(text: str) -> dict[str, str]:
        if "填空" in text:
            return {"quiz_type": "FILL_BLANK"}
        if "接龙" in text:
            return {"quiz_type": "RELAY"}
        if "默写" in text:
            return {"quiz_type": "FULL_DICTATION"}
        if any(kw in text for kw in ("诗意", "理解", "问答")):
            return {"quiz_type": "MEANING"}
        return {}

    def route(self, message: str) -> RouteResult:
        """Classify user message into a deterministic command or an LLM teaching intent."""
        cleaned = message.strip()
        normalized = cleaned.rstrip("？?。！! ")

        if normalized in self._TODAY_PATTERNS:
            return RouteResult(intent="TODAY_POEM", handler_type="deterministic")

        if normalized in self._PREVIEW_NEXT_PATTERNS:
            return RouteResult(intent="PREVIEW_NEXT", handler_type="deterministic")

        if normalized in self._PROGRESS_PATTERNS:
            return RouteResult(intent="PROGRESS", handler_type="deterministic")

        if normalized in self._REVIEW_PATTERNS:
            return RouteResult(intent="REVIEW_LIST", handler_type="deterministic")

        if normalized in self._PAUSE_PATTERNS:
            return RouteResult(intent="PAUSE_PUSH", handler_type="deterministic")

        if normalized in self._RESUME_PATTERNS:
            return RouteResult(intent="RESUME_PUSH", handler_type="deterministic")

        if normalized in self._CANCEL_QUIZ_PATTERNS:
            return RouteResult(intent="CANCEL_QUIZ", handler_type="deterministic")

        match = self._SWITCH_BRACKET_RE.match(cleaned) or self._SWITCH_PLAIN_RE.match(cleaned)
        if match:
            title = match.group(1).strip()
            if title:
                return RouteResult(
                    intent="SWITCH_POEM",
                    handler_type="deterministic",
                    params={"title": title},
                )

        if any(kw in normalized for kw in self._TODAY_QUIZ_KEYWORDS):
            return RouteResult(
                intent="TODAY_QUIZ",
                handler_type="deterministic",
                params=self._extract_quiz_mode(normalized),
            )

        if any(kw in normalized for kw in self._QUIZ_KEYWORDS):
            return RouteResult(
                intent="QUIZ",
                handler_type="deterministic",
                params=self._extract_quiz_mode(normalized),
            )

        # Natural-language / LLM teaching intents

        if any(kw in normalized for kw in ("赏析", "为什么", "表达技巧", "意象", "写作特点")):
            return RouteResult(intent="APPRECIATE", handler_type="llm")

        if any(kw in normalized for kw in ("解释", "什么意思", "翻译", "怎么理解", "读音")):
            return RouteResult(intent="EXPLAIN", handler_type="llm")

        if any(kw in normalized for kw in ("作者", "背景", "朝代", "经历", "生平")):
            return RouteResult(intent="AUTHOR_OR_BG", handler_type="llm")

        return RouteResult(intent="GENERAL_CHAT", handler_type="llm")
