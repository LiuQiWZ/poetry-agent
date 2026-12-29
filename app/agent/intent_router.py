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
    _SET_PUSH_TIME_RE = re.compile(r"^(?:设置推送时间|修改推送时间)\s*[:：]?\s*(.*)$")
    _SET_TIMEZONE_RE = re.compile(r"^(?:设置时区|修改时区)\s*[:：]?\s*(.*)$")
    _SET_PUSH_COUNT_RE = re.compile(
        r"^(?:设置)?(?:每天|每日)(?:推送|推)(?:数量|诗)?\s*[:：]?\s*([0-9一二两三四五六七八九十]+)\s*首?$"
    )
    _SKIP_COUNT_RE = re.compile(
        r"^(?:跳过|进度往后推|往后推|快进|向后推)\s*([0-9]+)\s*首$"
    )
    _JUMP_SEQ_RE = re.compile(
        r"^(?:设置进度到|进度调到|跳到|跳转到|从)\s*第\s*([0-9]+)\s*首(?:开始)?$"
    )
    _JUMP_TITLE_RE = re.compile(
        r"^(?:设置进度到|进度调到|跳到|跳转到|从)\s*《([^》]+)》(?:开始)?$"
    )
    _SKIP_ONE_PATTERNS = frozenset(
        {"跳过这首", "跳过", "这首已掌握", "我已熟悉", "这首太熟了", "已熟悉这首", "这首会了"}
    )
    _LEARN_NEXT_NOW_PATTERNS = frozenset(
        {"再来一首", "再学一首", "提前学下一首", "提前学习下一首", "推一首新诗", "继续下一首"}
    )
    _VIEW_PLAN_PATTERNS = frozenset({"学习计划", "我的学习计划", "查看学习计划", "推送计划"})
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
    _WEEKLY_REPORT_PATTERNS = frozenset({"学习周报", "本周报告", "周报", "我的周报"})
    _HELP_PATTERNS = frozenset({"帮助", "菜单", "帮助菜单", "指令", "命令", "功能列表", "help"})
    _PAUSE_PATTERNS = frozenset({"暂停推送", "关闭推送"})
    _RESUME_PATTERNS = frozenset({"恢复推送", "开启推送"})
    _CANCEL_QUIZ_PATTERNS = frozenset({"退出测试", "取消测试", "结束测试", "不考了"})
    _QUIZ_HINT_PATTERNS = frozenset({"提示一下", "给个提示", "提示", "来点提示", "提示下"})
    _QUIZ_SWAP_KEYWORDS = ("换一题", "换一道", "换题", "重出一题")
    _TODAY_QUIZ_KEYWORDS = ("今日背诵", "今天背诵")
    _QUIZ_KEYWORDS = ("考考我", "背诵测试", "诗句填空", "上下句接龙", "全文默写", "出题", "默写")
    _READ_ALOUD_EXACT = frozenset(
        {
            "朗读",
            "朗读这首诗",
            "语音朗读",
            "听诗",
            "朗诵",
            "朗诵这首诗",
            "读一下",
            "男声朗读",
            "女声朗读",
            "用男声朗读",
            "用女声朗读",
            "男声朗诵",
            "女声朗诵",
        }
    )
    _READ_ALOUD_TITLE_RE = re.compile(
        r"^(?:(?:用)?(?:男声|女声)?(?:语音)?(?:朗读|朗诵|听))\s*《([^》]+)》$"
    )
    _COMPARE_PAIR_RE = re.compile(
        r"^(?:请)?(?:对比|比较)(?:一下)?\s*(.+?)\s*(?:和|与|跟)\s*(.+?)$"
    )
    _TOPIC_SUFFIX_RE = re.compile(r"^(.+?)(?:专题学习|专题赏析|专题)$")
    _POET_POEMS_RE = re.compile(r"^(?:请)?(?:讲讲|介绍一下|介绍|看看)\s*(.+?)\s*的诗$")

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

        if normalized.lower() in self._HELP_PATTERNS:
            return RouteResult(intent="HELP", handler_type="deterministic")

        if normalized in self._TODAY_PATTERNS:
            return RouteResult(intent="TODAY_POEM", handler_type="deterministic")

        if normalized in self._PREVIEW_NEXT_PATTERNS:
            return RouteResult(intent="PREVIEW_NEXT", handler_type="deterministic")

        if normalized in self._PROGRESS_PATTERNS:
            return RouteResult(intent="PROGRESS", handler_type="deterministic")

        if normalized in self._REVIEW_PATTERNS:
            return RouteResult(intent="REVIEW_LIST", handler_type="deterministic")

        if normalized in self._WEEKLY_REPORT_PATTERNS:
            return RouteResult(intent="WEEKLY_REPORT", handler_type="deterministic")

        if normalized in self._PAUSE_PATTERNS:
            return RouteResult(intent="PAUSE_PUSH", handler_type="deterministic")

        if normalized in self._RESUME_PATTERNS:
            return RouteResult(intent="RESUME_PUSH", handler_type="deterministic")

        if normalized in self._VIEW_PLAN_PATTERNS:
            return RouteResult(intent="VIEW_STUDY_PLAN", handler_type="deterministic")

        if normalized in self._SKIP_ONE_PATTERNS:
            return RouteResult(
                intent="ADVANCE_PROGRESS",
                handler_type="deterministic",
                params={"skip_count": "1", "mark_mastered": "true"},
            )

        if normalized in self._LEARN_NEXT_NOW_PATTERNS:
            return RouteResult(
                intent="ADVANCE_PROGRESS",
                handler_type="deterministic",
                params={"skip_count": "1", "mark_mastered": "false"},
            )

        count_match = self._SET_PUSH_COUNT_RE.match(normalized)
        if count_match:
            return RouteResult(
                intent="SET_DAILY_PUSH_COUNT",
                handler_type="deterministic",
                params={"count": count_match.group(1).strip()},
            )

        skip_match = self._SKIP_COUNT_RE.match(normalized)
        if skip_match:
            return RouteResult(
                intent="ADVANCE_PROGRESS",
                handler_type="deterministic",
                params={"skip_count": skip_match.group(1).strip(), "mark_mastered": "false"},
            )

        jump_seq_match = self._JUMP_SEQ_RE.match(normalized)
        if jump_seq_match:
            return RouteResult(
                intent="ADVANCE_PROGRESS",
                handler_type="deterministic",
                params={"target_sequence_no": jump_seq_match.group(1).strip()},
            )

        jump_title_match = self._JUMP_TITLE_RE.match(normalized)
        if jump_title_match:
            return RouteResult(
                intent="ADVANCE_PROGRESS",
                handler_type="deterministic",
                params={"target_title": jump_title_match.group(1).strip()},
            )

        if normalized in self._CANCEL_QUIZ_PATTERNS:
            return RouteResult(intent="CANCEL_QUIZ", handler_type="deterministic")

        if normalized in self._QUIZ_HINT_PATTERNS:
            return RouteResult(intent="QUIZ_HINT", handler_type="deterministic")

        if any(kw in normalized for kw in self._QUIZ_SWAP_KEYWORDS):
            return RouteResult(
                intent="QUIZ_SWAP",
                handler_type="deterministic",
                params=self._extract_quiz_mode(normalized),
            )

        push_time_match = self._SET_PUSH_TIME_RE.match(normalized)
        if push_time_match:
            return RouteResult(
                intent="SET_PUSH_TIME",
                handler_type="deterministic",
                params={"push_time": push_time_match.group(1).strip()},
            )

        tz_match = self._SET_TIMEZONE_RE.match(normalized)
        if tz_match:
            return RouteResult(
                intent="SET_TIMEZONE",
                handler_type="deterministic",
                params={"timezone": tz_match.group(1).strip()},
            )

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

        if normalized in self._READ_ALOUD_EXACT:
            params: dict[str, str] = {}
            if "男声" in normalized:
                params["voice_id"] = "tide"
            elif "女声" in normalized:
                params["voice_id"] = "stella"
            return RouteResult(
                intent="READ_ALOUD",
                handler_type="deterministic",
                params=params,
            )

        read_match = self._READ_ALOUD_TITLE_RE.match(normalized)
        if read_match:
            params = {"title": read_match.group(1).strip()}
            if "男声" in normalized:
                params["voice_id"] = "tide"
            elif "女声" in normalized:
                params["voice_id"] = "stella"
            return RouteResult(
                intent="READ_ALOUD",
                handler_type="deterministic",
                params=params,
            )

        # Natural-language / LLM teaching intents

        if "对比" in normalized or "比较" in normalized:
            bracket_titles = [t.strip() for t in re.findall(r"《([^》]+)》", normalized) if t.strip()]
            if len(bracket_titles) >= 2:
                return RouteResult(
                    intent="COMPARE_POEMS",
                    handler_type="llm",
                    params={"titles": "|".join(bracket_titles[:4])},
                )
            pair_match = self._COMPARE_PAIR_RE.match(normalized)
            if pair_match:
                t1 = pair_match.group(1).strip("《》 ")
                t2 = pair_match.group(2).strip("《》 ")
                if t1 and t2:
                    return RouteResult(
                        intent="COMPARE_POEMS",
                        handler_type="llm",
                        params={"titles": f"{t1}|{t2}"},
                    )

        topic_match = self._TOPIC_SUFFIX_RE.match(normalized) or self._POET_POEMS_RE.match(
            normalized
        )
        if topic_match:
            topic = topic_match.group(1).strip()
            if topic:
                return RouteResult(
                    intent="TOPIC_STUDY",
                    handler_type="llm",
                    params={"topic": topic},
                )

        if any(kw in normalized for kw in ("赏析", "为什么", "表达技巧", "意象", "写作特点")):
            return RouteResult(intent="APPRECIATE", handler_type="llm")

        if any(kw in normalized for kw in ("解释", "什么意思", "翻译", "怎么理解", "读音")):
            return RouteResult(intent="EXPLAIN", handler_type="llm")

        if any(kw in normalized for kw in ("作者", "背景", "朝代", "经历", "生平")):
            return RouteResult(intent="AUTHOR_OR_BG", handler_type="llm")

        return RouteResult(intent="GENERAL_CHAT", handler_type="llm")
