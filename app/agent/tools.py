"""Business tools exposed to PoetryAgent with strict per-user isolation."""

import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import STUDY_STATUSES
from app.models.poem import Poem
from app.models.review import ReviewRecord
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_current_poem",
            "description": "获取用户当前正在学习的诗词原文和知识库资料。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_poem_by_title",
            "description": "根据诗名从知识库查询诗词，可选是否切换当前对话学习上下文。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "诗名，不含书名号"},
                    "switch_context": {
                        "type": "boolean",
                        "description": "是否将该诗设为当前对话学习诗词",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "explain_poem",
            "description": "从知识库获取当前诗词的原文分行、白话译文和重点字词注释，用于解释字词或诗句。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "需要解释的字词、诗句或句号（如“第二句”）",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_author_info",
            "description": "获取当前学习诗词的作者、朝代及知识库中已确认的作者相关背景资料。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_background",
            "description": "获取当前学习诗词的创作背景、可信度等级和资料来源。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "appreciate_poem",
            "description": "获取当前学习诗词的体裁、原文与文学赏析资料。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_quiz",
            "description": "获取当前学习诗词的分行原文与注释，用于生成一道背诵测试题。",
            "parameters": {
                "type": "object",
                "properties": {
                    "quiz_type": {
                        "type": "string",
                        "description": "题型偏好，如 fill_blank / relay / dictation / meaning",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_learning_result",
            "description": "保存当前用户的学习状态、是否背诵成功和掌握程度（1~5）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "poem_id": {"type": "integer", "description": "诗词ID，默认当前诗词"},
                    "study_status": {
                        "type": "string",
                        "enum": ["PUSHED", "LEARNING", "COMPLETED", "REVIEWING"],
                    },
                    "memorized": {"type": "boolean"},
                    "mastery_level": {"type": "integer", "minimum": 0, "maximum": 5},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_learning_progress",
            "description": "查询当前用户的学习进度统计与已学记录。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_review_list",
            "description": "查询当前用户的待复习诗词列表。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_poems_by_topic",
            "description": "按诗人、体裁或题材关键词从知识库联合检索多首诗词（用于诗人专题、边塞诗专题等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "专题或题材关键词，如 李白、边塞、送别"},
                    "author": {"type": "string", "description": "可选诗人姓名"},
                    "category": {"type": "string", "description": "可选体裁，如 五言绝句"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_poems",
            "description": "从知识库同时查询多首指定诗名的完整资料，用于跨篇目对比分析。",
            "parameters": {
                "type": "object",
                "properties": {
                    "titles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要对比的诗名列表（不含书名号）",
                    }
                },
                "required": ["titles"],
            },
        },
    },
]


class ToolExecutor:
    """Executes PoetryAgent business tools scoped strictly to a single user."""

    def __init__(
        self,
        db: Session,
        user: User,
        *,
        poem_repo: PoemRepository | None = None,
        user_repo: UserRepository | None = None,
        learning_repo: LearningRepository | None = None,
    ) -> None:
        self.db = db
        self.user = user
        self.poem_repo = poem_repo or PoemRepository()
        self.user_repo = user_repo or UserRepository()
        self.learning_repo = learning_repo or LearningRepository()

    def _active_poem(self) -> Poem | None:
        if self.user.current_poem_id is not None:
            poem = self.poem_repo.get_by_id(self.db, self.user.current_poem_id)
            if poem is not None:
                return poem
        return self.poem_repo.get_next_active_from_sequence(
            self.db, self.user.next_sequence_no
        )

    @staticmethod
    def _serialize_poem(poem: Poem) -> dict[str, Any]:
        return {
            "id": poem.id,
            "sequence_no": poem.sequence_no,
            "title": poem.title,
            "author": poem.author,
            "dynasty": poem.dynasty,
            "category": poem.category,
            "lines": poem.content.splitlines(),
            "translation": poem.translation,
            "annotations": poem.annotations,
            "background": {
                "text": poem.background,
                "confidence": poem.background_confidence,
                "source": poem.background_source,
            },
            "appreciation": poem.appreciation,
            "source": poem.source,
        }

    def get_current_poem(self) -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "知识库暂无可用诗词"}
        return {"found": True, "poem": self._serialize_poem(poem)}

    def get_poem_by_title(
        self, title: str, switch_context: bool = False
    ) -> dict[str, Any]:
        clean_title = title.strip().strip("《》")
        poem = self.poem_repo.get_by_title(self.db, clean_title)
        if poem is None:
            return {"found": False, "title": clean_title, "message": f"未在知识库找到《{clean_title}》"}
        if switch_context:
            self.user_repo.update_progress(self.db, self.user, current_poem_id=poem.id)
        return {"found": True, "switched": switch_context, "poem": self._serialize_poem(poem)}

    def explain_poem(self, target: str = "") -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "当前没有可解释的诗词"}
        return {
            "found": True,
            "target": target,
            "title": poem.title,
            "author": poem.author,
            "lines": poem.content.splitlines(),
            "translation": poem.translation,
            "annotations": poem.annotations,
        }

    def get_author_info(self) -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "当前没有学习中的诗词"}
        return {
            "found": True,
            "title": poem.title,
            "author": poem.author,
            "dynasty": poem.dynasty,
            "background": poem.background,
            "background_confidence": poem.background_confidence,
            "background_source": poem.background_source,
            "note": "仅可基于可靠唐代史料与知识库背景介绍作者，未知内容请明示不确定。",
        }

    def get_background(self) -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "当前没有学习中的诗词"}
        return {
            "found": True,
            "title": poem.title,
            "author": poem.author,
            "background": poem.background,
            "confidence": poem.background_confidence,
            "source": poem.background_source,
        }

    def appreciate_poem(self) -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "当前没有学习中的诗词"}
        return {
            "found": True,
            "title": poem.title,
            "author": poem.author,
            "category": poem.category,
            "lines": poem.content.splitlines(),
            "appreciation": poem.appreciation,
        }

    def generate_quiz(self, quiz_type: str = "fill_blank") -> dict[str, Any]:
        poem = self._active_poem()
        if poem is None:
            return {"found": False, "message": "当前没有可用于出题的诗词"}
        return {
            "found": True,
            "quiz_type": quiz_type,
            "title": poem.title,
            "author": poem.author,
            "lines": poem.content.splitlines(),
            "instruction": "一次只出一道题，等待用户作答后再判分，不要在题面直接给出答案。",
        }

    def save_learning_result(
        self,
        poem_id: int | None = None,
        study_status: str | None = None,
        memorized: bool | None = None,
        mastery_level: int | None = None,
    ) -> dict[str, Any]:
        target_poem = (
            self.poem_repo.get_by_id(self.db, poem_id)
            if poem_id is not None
            else self._active_poem()
        )
        if target_poem is None:
            return {"saved": False, "message": "未找到对应诗词"}

        if study_status is not None and study_status not in STUDY_STATUSES:
            return {"saved": False, "message": f"非法状态: {study_status}"}

        now_utc = datetime.now(ZoneInfo("UTC"))
        local_date = now_utc.astimezone(ZoneInfo(self.user.timezone)).date()
        record, _ = self.learning_repo.create_or_get(
            self.db,
            user_id=self.user.id,
            poem_id=target_poem.id,
            study_date=local_date,
            study_status=study_status or "LEARNING",
        )
        completed_at = now_utc if study_status == "COMPLETED" else record.completed_at
        self.learning_repo.update_status(
            self.db,
            record,
            study_status=study_status,
            memorized=memorized,
            mastery_level=mastery_level,
            completed_at=completed_at,
        )
        return {
            "saved": True,
            "poem_id": target_poem.id,
            "title": target_poem.title,
            "study_status": record.study_status,
            "memorized": record.memorized,
            "mastery_level": record.mastery_level,
        }

    def get_learning_progress(self) -> dict[str, Any]:
        records = self.learning_repo.list_by_user(self.db, self.user.id)
        current_poem = self._active_poem()
        return {
            "feishu_open_id": self.user.feishu_open_id,
            "next_sequence_no": self.user.next_sequence_no,
            "current_poem_title": current_poem.title if current_poem else None,
            "studied_count": len(records),
            "completed_count": sum(1 for r in records if r.study_status == "COMPLETED"),
            "memorized_count": sum(1 for r in records if r.memorized),
            "push_enabled": self.user.push_enabled,
        }

    def get_review_list(self) -> dict[str, Any]:
        stmt = (
            select(ReviewRecord, Poem.title)
            .join(Poem, Poem.id == ReviewRecord.poem_id)
            .where(
                ReviewRecord.user_id == self.user.id,
                ReviewRecord.review_status == "PENDING",
            )
            .order_by(ReviewRecord.review_date.asc())
        )
        rows = self.db.execute(stmt).all()
        items = [
            {
                "poem_id": rec.poem_id,
                "title": title,
                "review_date": rec.review_date.isoformat(),
                "review_status": rec.review_status,
            }
            for rec, title in rows
        ]
        return {"count": len(items), "items": items}

    def search_poems_by_topic(
        self,
        topic: str = "",
        author: str = "",
        category: str = "",
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search multiple KB poems matching a poet, genre, or thematic topic."""
        poems = self.poem_repo.search_poems(
            self.db,
            query=topic or None,
            author=author or None,
            category=category or None,
            limit=limit,
        )
        return {
            "found": bool(poems),
            "topic": topic,
            "author": author,
            "category": category,
            "count": len(poems),
            "poems": [self._serialize_poem(p) for p in poems],
        }

    def compare_poems(self, titles: list[str]) -> dict[str, Any]:
        """Fetch full KB data for multiple poem titles for side-by-side comparison."""
        found, missing = self.poem_repo.get_by_titles(self.db, titles)
        return {
            "found": bool(found),
            "matched_count": len(found),
            "missing_titles": missing,
            "poems": [self._serialize_poem(p) for p in found],
        }

    def execute(self, tool_name: str, arguments_json: str) -> str:
        """Dispatch a tool call by name and return JSON-serialized output."""
        dispatch = {
            "get_current_poem": self.get_current_poem,
            "get_poem_by_title": self.get_poem_by_title,
            "explain_poem": self.explain_poem,
            "get_author_info": self.get_author_info,
            "get_background": self.get_background,
            "appreciate_poem": self.appreciate_poem,
            "generate_quiz": self.generate_quiz,
            "save_learning_result": self.save_learning_result,
            "get_learning_progress": self.get_learning_progress,
            "get_review_list": self.get_review_list,
            "search_poems_by_topic": self.search_poems_by_topic,
            "compare_poems": self.compare_poems,
        }
        handler = dispatch.get(tool_name)
        if handler is None:
            return json.dumps({"error": f"Unknown tool: {tool_name}"}, ensure_ascii=False)

        try:
            kwargs = json.loads(arguments_json) if arguments_json else {}
            if not isinstance(kwargs, dict):
                kwargs = {}
            result = handler(**kwargs)
        except Exception as exc:
            result = {"error": f"Tool execution error: {exc}"}

        return json.dumps(result, ensure_ascii=False)
