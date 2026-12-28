"""Four-mode recitation quiz generation, grading, and configurable spaced-repetition reviews."""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.agent.prompt import format_poem_context
from app.core.config import Settings, get_settings
from app.core.constants import MIN_SM2_EASE_FACTOR, QUIZ_TYPES
from app.core.exceptions import AppException, ResourceNotFoundError
from app.core.logger import get_logger
from app.integrations.llm.base import BaseLLMClient, LLMClientError, LLMMessage
from app.integrations.llm.deepseek import DeepSeekClient
from app.models.poem import Poem
from app.models.quiz_session import QuizSession
from app.models.review import ReviewRecord
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.quiz_repository import QuizRepository
from app.repositories.review_repository import ReviewRepository
from app.repositories.user_repository import UserRepository

logger = get_logger(__name__)

_STRIP_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’（）《》,.!?;:\"'()\-—…]+")


def normalize_poetry_text(text: str) -> str:
    """Normalize whitespace and punctuation for deterministic recitation comparison."""
    return _STRIP_PUNCT_RE.sub("", text).strip()


def _parse_json_object(raw_text: str) -> dict | None:
    """Extract a JSON object from an LLM response string if valid."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


@dataclass(slots=True)
class QuizGradeResult:
    """Outcome of grading a user's answer to an active QuizSession."""

    quiz_id: int
    poem_id: int
    poem_title: str
    quiz_type: str
    score: int
    is_correct: bool
    expected_answer: str
    feedback: str
    mastery_level: int
    next_review_date: date


class ReviewService:
    """Coordinates 4-mode recitation quizzes, mastery tracking, and spaced-repetition scheduling."""

    def __init__(
        self,
        *,
        llm_client: BaseLLMClient | None = None,
        settings: Settings | None = None,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        learning_repo: LearningRepository | None = None,
        quiz_repo: QuizRepository | None = None,
        review_repo: ReviewRepository | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm_client = llm_client or DeepSeekClient(settings=self.settings)
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.quiz_repo = quiz_repo or QuizRepository()
        self.review_repo = review_repo or ReviewRepository()

    @staticmethod
    def resolve_quiz_type(raw_type: str | None, *, attempt_count: int = 0) -> str:
        """Map user input/type name to one of the 4 canonical quiz types."""
        if not raw_type:
            cycle = ("FILL_BLANK", "RELAY", "FULL_DICTATION", "MEANING")
            return cycle[attempt_count % len(cycle)]

        normalized = raw_type.strip().upper()
        alias_map = {
            "FILL_BLANK": "FILL_BLANK",
            "填空": "FILL_BLANK",
            "诗句填空": "FILL_BLANK",
            "RELAY": "RELAY",
            "接龙": "RELAY",
            "上下句接龙": "RELAY",
            "FULL_DICTATION": "FULL_DICTATION",
            "DICTATION": "FULL_DICTATION",
            "默写": "FULL_DICTATION",
            "全文默写": "FULL_DICTATION",
            "MEANING": "MEANING",
            "诗意": "MEANING",
            "理解": "MEANING",
        }
        if normalized in alias_map:
            return alias_map[normalized]
        for key, mapped in alias_map.items():
            if key in raw_type:
                return mapped
        if normalized in QUIZ_TYPES:
            return normalized
        raise AppException(
            f"Unsupported quiz_type: {raw_type}",
            status_code=422,
            error_code="INVALID_QUIZ_TYPE",
        )

    def _build_question_and_answer(
        self, poem: Poem, quiz_type: str, attempt_count: int
    ) -> tuple[str, str]:
        """Generate exactly one question and its reference answer from KB/LLM."""
        lines = poem.content.splitlines()

        if quiz_type == "FILL_BLANK":
            # Default blank to line 2 on first attempt (index 1) and rotate across lines.
            target_idx = (1 + attempt_count) % len(lines)
            expected = lines[target_idx]
            display_lines = []
            for idx, line in enumerate(lines, start=1):
                if idx - 1 == target_idx:
                    display_lines.append(f"第{idx}句：________")
                else:
                    display_lines.append(f"第{idx}句：{line}")
            question = (
                f"【诗句填空 · 《{poem.title}》（{poem.author}）】\n"
                f"请补全空缺的第 {target_idx + 1} 句：\n\n"
                + "\n".join(display_lines)
                + "\n\n请直接回复你的答案，答完后我会为你判分和讲解。"
            )
            return question, expected

        if quiz_type == "RELAY":
            if len(lines) < 2:
                expected = lines[0]
                question = (
                    f"【上下句接龙 · 《{poem.title}》】\n请默写全句：\n\n请直接回复你的答案。"
                )
                return question, expected
            prompt_idx = attempt_count % (len(lines) - 1)
            prompt_line = lines[prompt_idx]
            expected = lines[prompt_idx + 1]
            question = (
                f"【上下句接龙 · 《{poem.title}》（{poem.author}）】\n"
                f"请写出下面这句诗的下一句：\n\n"
                f"> {prompt_line}\n\n"
                f"请直接回复下一句原文，答完后我会为你判分和讲解。"
            )
            return question, expected

        if quiz_type == "FULL_DICTATION":
            question = (
                f"【全文默写 · 《{poem.title}》】\n"
                f"请完整默写 [{poem.dynasty}] {poem.author} 的《{poem.title}》（共 {len(lines)} 句，换行或连续输入均可）：\n\n"
                f"请直接作答，答完后我会为你逐句核对并判分。"
            )
            return question, poem.content

        # quiz_type == "MEANING"
        return self._build_meaning_question(poem, attempt_count)

    def _build_meaning_question(self, poem: Poem, attempt_count: int) -> tuple[str, str]:
        """Generate one comprehension question grounded in KB annotations/translation."""
        prompt = (
            f"{format_poem_context(poem)}\n\n"
            "请基于以上系统知识库内容，出【一道】“根据诗意或重点字词理解”的简答题（只出一题，不要在题面泄露答案）。\n"
            '请严格只输出 JSON：{"question": "题干", "reference_answer": "标准参考答案"}'
        )
        try:
            resp = self.llm_client.chat_completion(
                [
                    LLMMessage(
                        role="system",
                        content="你是严谨的古典文学出题老师，必须严格输出 JSON，且不编造知识库外信息。",
                    ),
                    LLMMessage(role="user", content=prompt),
                ],
                temperature=0.2,
                max_tokens=400,
            )
            parsed = _parse_json_object(resp.content)
            if parsed and parsed.get("question") and parsed.get("reference_answer"):
                q_text = (
                    f"【诗意理解题 · 《{poem.title}》（{poem.author}）】\n"
                    f"{str(parsed['question']).strip()}\n\n"
                    f"请用自己的话回答，答完后我会为你点评和判分。"
                )
                return q_text, str(parsed["reference_answer"]).strip()
        except LLMClientError as exc:
            logger.warning("MEANING quiz generation fell back to KB template: %s", exc)

        # Deterministic KB fallback when LLM is unavailable or unconfigured.
        if poem.annotations:
            ann = poem.annotations[attempt_count % len(poem.annotations)]
            word = ann.get("word", "")
            ctx = ann.get("context", "")
            ref = f"古汉语含义：{ann.get('classical_meaning', '')}；在“{ctx}”中意为：{ann.get('meaning', '')}"
            q_text = (
                f"【诗意理解题 · 《{poem.title}》（{poem.author}）】\n"
                f"在诗句“{ctx}”中，“{word}”是什么意思？结合诗句简要说明。\n\n"
                f"请直接作答，答完后我会为你点评和判分。"
            )
            return q_text, ref

        q_text = (
            f"【诗意理解题 · 《{poem.title}》（{poem.author}）】\n"
            f"请用白话概括《{poem.title}》所表达的主要情景或情感。\n\n"
            f"请直接作答。"
        )
        return q_text, poem.translation

    def start_quiz(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        poem_id: int | None = None,
        quiz_type: str | None = None,
        use_today_mainline: bool = False,
    ) -> QuizSession:
        """Create one persistent ACTIVE QuizSession (cancelling any stale active session)."""
        user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)

        target_poem: Poem | None = None
        if poem_id is not None:
            target_poem = self.poem_repo.get_by_id(db, poem_id)
        elif use_today_mainline:
            target_poem = self.poem_repo.get_next_active_from_sequence(
                db, user.next_sequence_no
            ) or (
                self.poem_repo.get_by_id(db, user.current_poem_id)
                if user.current_poem_id
                else None
            )
        else:
            if user.current_poem_id is not None:
                target_poem = self.poem_repo.get_by_id(db, user.current_poem_id)
            if target_poem is None:
                target_poem = self.poem_repo.get_next_active_from_sequence(
                    db, user.next_sequence_no
                )

        if target_poem is None:
            raise ResourceNotFoundError("No poem available for quiz")

        if user.current_poem_id is None:
            self.user_repo.update_progress(db, user, current_poem_id=target_poem.id)

        self.quiz_repo.cancel_active_for_user(db, user.id)
        attempt_count = self.quiz_repo.count_by_user_and_poem(
            db, user.id, target_poem.id
        )
        resolved_type = self.resolve_quiz_type(quiz_type, attempt_count=attempt_count)
        question_text, expected_answer = self._build_question_and_answer(
            target_poem, resolved_type, attempt_count
        )
        quiz = self.quiz_repo.create(
            db,
            user_id=user.id,
            poem_id=target_poem.id,
            quiz_type=resolved_type,
            question_text=question_text,
            expected_answer=expected_answer,
        )
        db.commit()
        db.refresh(quiz)
        return quiz

    def cancel_active_quiz(self, db: Session, feishu_open_id: str) -> int:
        """Cancel any active quiz session for a user."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return 0
        cancelled = self.quiz_repo.cancel_active_for_user(db, user.id)
        if cancelled:
            db.commit()
        return cancelled

    def get_active_quiz_hint(
        self, db: Session, *, feishu_open_id: str
    ) -> tuple[str, Poem | None] | None:
        """Return a non-spoiler hint for the user's ACTIVE quiz session, or None if none active."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return None
        quiz = self.quiz_repo.get_active_by_user(db, user.id)
        if quiz is None:
            return None
        poem = self.poem_repo.get_by_id(db, quiz.poem_id)
        if poem is None:
            return None

        if quiz.quiz_type in ("FILL_BLANK", "RELAY"):
            norm_answer = normalize_poetry_text(quiz.expected_answer)
            char_count = len(norm_answer)
            first_char = norm_answer[0] if char_count > 1 else ""
            clue = (
                f"首字提示：“{first_char}……”，共 {char_count} 个字。"
                if first_char
                else f"共 {char_count} 个字。"
            )
            hint_text = (
                f"【答题提示 · 《{poem.title}》】\n"
                f"- {clue}\n"
                f"- 作品体裁：{poem.category}（{poem.author}）\n"
                f"- 思路提示：可结合前后诗句语境与韵脚推敲；若想换道题，可发送“换一题”。"
            )
            return hint_text, poem

        if quiz.quiz_type == "FULL_DICTATION":
            lines = poem.content.splitlines()
            first_chars = []
            for idx, line in enumerate(lines, start=1):
                line_norm = normalize_poetry_text(line)
                lead = f"“{line_norm[0]}……”" if line_norm else "……"
                first_chars.append(f"第{idx}句 {lead}")
            hint_text = (
                f"【默写提示 · 《{poem.title}》（{poem.author}）】\n"
                f"- 体裁与句数：{poem.category}，共 {len(lines)} 句\n"
                f"- 各句首字：{' / '.join(first_chars)}\n"
                f"- 请按顺序作答，也可发送“换一题”切换题型。"
            )
            return hint_text, poem

        # MEANING quiz hint without spoiling reference answer
        keywords = [
            ann.get("word", "")
            for ann in (poem.annotations or [])
            if ann.get("word") and ann.get("word") not in quiz.expected_answer
        ]
        if not keywords and poem.annotations:
            keywords = [str(poem.annotations[0].get("word", ""))]
        keyword_line = (
            f"- 重点关注字词：{', '.join(k for k in keywords[:3] if k)}\n"
            if any(keywords)
            else ""
        )
        hint_text = (
            f"【诗意理解提示 · 《{poem.title}》（{poem.author}）】\n"
            f"{keyword_line}"
            f"- 作答方向：结合本诗《{poem.title}》的场景画面与诗人的情感转折用自己的话概括即可。\n"
            f"- 如需切换题型，可发送“换一题”。"
        )
        return hint_text, poem

    def swap_active_quiz(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        quiz_type: str | None = None,
    ) -> QuizSession | None:
        """Replace an ACTIVE quiz session with a fresh question on the same poem."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return None
        active_quiz = self.quiz_repo.get_active_by_user(db, user.id)
        if active_quiz is None:
            return None

        target_type = quiz_type
        if not target_type:
            cycle = ("FILL_BLANK", "RELAY", "FULL_DICTATION", "MEANING")
            if active_quiz.quiz_type in cycle:
                idx = cycle.index(active_quiz.quiz_type)
                target_type = cycle[(idx + 1) % len(cycle)]
            else:
                target_type = "FILL_BLANK"

        return self.start_quiz(
            db,
            feishu_open_id=feishu_open_id,
            poem_id=active_quiz.poem_id,
            quiz_type=target_type,
        )

    def _grade_objective(
        self, poem: Poem, quiz: QuizSession, user_answer: str
    ) -> tuple[int, bool, str]:
        """Grade FILL_BLANK, RELAY, or FULL_DICTATION via normalized text comparison."""
        expected_norm = normalize_poetry_text(quiz.expected_answer)
        actual_norm = normalize_poetry_text(user_answer)
        is_exact = bool(actual_norm) and actual_norm == expected_norm

        if quiz.quiz_type == "FULL_DICTATION":
            expected_lines = poem.content.splitlines()
            expected_line_norms = [normalize_poetry_text(ln) for ln in expected_lines]
            if is_exact:
                score = 100
                is_correct = True
                detail = "全文默写完全正确！"
            else:
                matched = sum(1 for ln in expected_line_norms if ln and ln in actual_norm)
                score = int(round((matched / max(len(expected_line_norms), 1)) * 100))
                is_correct = False
                missing = [
                    f"第{idx}句：{ln}"
                    for idx, (ln, lnorm) in enumerate(
                        zip(expected_lines, expected_line_norms), start=1
                    )
                    if lnorm not in actual_norm
                ]
                detail = (
                    f"默写有误（命中 {matched}/{len(expected_lines)} 句）。"
                    + ("未匹配诗句：" + " / ".join(missing) if missing else "请核对字词顺序或错别字。")
                )
        else:
            if is_exact:
                score = 100
                is_correct = True
                detail = "回答完全正确！"
            else:
                score = 0
                is_correct = False
                detail = f"回答有误。你的答案：“{user_answer.strip()}”与标准原文不一致。"

        explanation = self._build_answer_explanation(poem, quiz, detail)
        return score, is_correct, explanation

    def _build_answer_explanation(
        self, poem: Poem, quiz: QuizSession, verdict_summary: str
    ) -> str:
        """Assemble grading verdict, canonical answer, and KB explanation."""
        return (
            f"{verdict_summary}\n"
            f"【正确答案】\n{quiz.expected_answer}\n\n"
            f"【原诗对照 · 《{poem.title}》】\n{poem.content}\n\n"
            f"【译文参考】\n{poem.translation}"
        )

    def _grade_meaning(
        self, poem: Poem, quiz: QuizSession, user_answer: str
    ) -> tuple[int, bool, str]:
        """Grade MEANING answer via LLM semantic evaluation with deterministic fallback."""
        eval_prompt = (
            f"{format_poem_context(poem)}\n\n"
            f"题目：{quiz.question_text}\n"
            f"参考答案：{quiz.expected_answer}\n"
            f"学生回答：{user_answer}\n\n"
            "请按 0-100 评分（>=60 算通过），指出优点与遗漏，并给出标准答案和简要解析。\n"
            '严格只输出 JSON：{"score": 85, "is_correct": true, "feedback": "点评与解析"}'
        )
        try:
            resp = self.llm_client.chat_completion(
                [
                    LLMMessage(
                        role="system",
                        content="你是严格而温和的古诗文阅卷老师，必须严格输出 JSON。",
                    ),
                    LLMMessage(role="user", content=eval_prompt),
                ],
                temperature=0.2,
                max_tokens=500,
            )
            parsed = _parse_json_object(resp.content)
            if parsed and "score" in parsed:
                score = max(0, min(100, int(parsed["score"])))
                is_correct = bool(parsed.get("is_correct", score >= 60))
                raw_feedback = str(parsed.get("feedback", "")).strip()
                feedback = (
                    f"{'回答准确！' if is_correct else '回答还需完善。'}（得分：{score}/100）\n"
                    f"{raw_feedback}\n\n"
                    f"【参考答案】\n{quiz.expected_answer}"
                )
                return score, is_correct, feedback
        except (LLMClientError, ValueError, TypeError) as exc:
            logger.warning("MEANING quiz grading fell back to keyword check: %s", exc)

        # Fallback: character overlap against reference answer
        ref_chars = set(normalize_poetry_text(quiz.expected_answer))
        ans_chars = set(normalize_poetry_text(user_answer))
        overlap = len(ref_chars & ans_chars) / max(len(ref_chars), 1)
        score = min(100, int(round(overlap * 140))) if ans_chars else 0
        is_correct = score >= 60
        verdict = "回答基本切题！" if is_correct else "回答不够完整，建议结合注释再理解一次。"
        return score, is_correct, (
            f"{verdict}（得分：{score}/100）\n"
            f"【参考答案】\n{quiz.expected_answer}\n\n"
            f"【译文参考】\n{poem.translation}"
        )

    @staticmethod
    def score_to_sm2_quality(score: int) -> int:
        """Map 0-100 quiz score to SM-2 quality grade (0-5)."""
        clamped = max(0, min(100, int(score)))
        if clamped >= 95:
            return 5
        if clamped >= 80:
            return 4
        if clamped >= 60:
            return 3
        if clamped >= 40:
            return 2
        if clamped >= 20:
            return 1
        return 0

    def schedule_next_review(
        self,
        db: Session,
        *,
        user: User,
        poem_id: int,
        is_correct: bool,
        now_utc: datetime,
        score: int | None = None,
    ) -> date:
        """Schedule next spaced-repetition review using simplified SM-2 when score is given."""
        local_today = now_utc.astimezone(ZoneInfo(user.timezone)).date()
        effective_score = score if score is not None else (100 if is_correct else 0)

        pending = self.review_repo.get_pending_for_user_and_poem(db, user.id, poem_id)
        if pending is not None:
            self.review_repo.complete(
                db,
                pending,
                score=effective_score,
                review_result="PASS" if is_correct else "FAIL",
                completed_at=now_utc,
            )

        intervals = self.settings.review_intervals_days
        state = self.review_repo.get_or_create_state(db, user.id, poem_id)

        if self.settings.review_sm2_enabled and score is not None:
            q = self.score_to_sm2_quality(score)
            if not is_correct and q >= 3:
                q = 2
            new_ef = max(
                MIN_SM2_EASE_FACTOR,
                state.ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)),
            )
            if not is_correct or q < 3:
                new_reps = 0
                days = self.settings.review_wrong_interval_days
            else:
                new_reps = state.repetitions + 1
                if new_reps == 1:
                    days = intervals[0]
                elif new_reps == 2:
                    days = intervals[1] if len(intervals) > 1 else 3
                else:
                    base_prev = max(
                        state.interval_days,
                        intervals[1] if len(intervals) > 1 else 3,
                    )
                    days = max(base_prev + 1, int(round(base_prev * new_ef)))

            state.ease_factor = round(new_ef, 3)
            state.repetitions = new_reps
            state.interval_days = days
            state.last_score = score
            db.flush()
        else:
            if is_correct:
                completed_count = self.review_repo.count_completed_for_poem(
                    db, user.id, poem_id
                )
                idx = min(completed_count, len(intervals) - 1)
                days = intervals[idx]
                state.repetitions += 1
            else:
                days = self.settings.review_wrong_interval_days
                state.repetitions = 0
            state.interval_days = days
            state.last_score = effective_score
            db.flush()

        next_date = local_today + timedelta(days=days)
        self.review_repo.create(
            db,
            user_id=user.id,
            poem_id=poem_id,
            review_date=next_date,
        )
        return next_date

    def submit_quiz_answer(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        answer: str,
    ) -> QuizGradeResult:
        """Grade the active QuizSession, update mastery, and schedule spaced review."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            raise ResourceNotFoundError("User not found", detail={"feishu_open_id": feishu_open_id})

        quiz = self.quiz_repo.get_active_by_user(db, user.id)
        if quiz is None:
            raise ResourceNotFoundError("No active quiz session found")

        poem = self.poem_repo.get_by_id(db, quiz.poem_id)
        if poem is None:
            raise ResourceNotFoundError("Poem not found", detail={"poem_id": quiz.poem_id})

        if quiz.quiz_type == "MEANING":
            score, is_correct, feedback = self._grade_meaning(poem, quiz, answer)
        else:
            score, is_correct, feedback = self._grade_objective(poem, quiz, answer)

        now_utc = datetime.now(ZoneInfo("UTC"))
        local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()

        self.quiz_repo.complete(
            db,
            quiz,
            score=score,
            feedback=feedback,
            completed_at=now_utc,
        )

        record, _ = self.learning_repo.create_or_get(
            db,
            user_id=user.id,
            poem_id=poem.id,
            study_date=local_date,
            study_status="LEARNING",
        )
        if is_correct:
            new_mastery = min(5, max(2, record.mastery_level + 1))
            new_memorized = True if quiz.quiz_type in ("FULL_DICTATION", "FILL_BLANK", "RELAY") or record.memorized else record.memorized
            new_status = "COMPLETED" if new_memorized else record.study_status
            completed_at = now_utc if new_status == "COMPLETED" else record.completed_at
        else:
            new_mastery = max(1, record.mastery_level - 1) if record.mastery_level > 0 else 1
            new_memorized = record.memorized
            new_status = "REVIEWING" if record.study_status == "COMPLETED" else "LEARNING"
            completed_at = record.completed_at

        self.learning_repo.update_status(
            db,
            record,
            study_status=new_status,
            memorized=new_memorized,
            mastery_level=new_mastery,
            completed_at=completed_at,
        )

        next_review_date = self.schedule_next_review(
            db,
            user=user,
            poem_id=poem.id,
            is_correct=is_correct,
            now_utc=now_utc,
            score=score,
        )
        db.commit()

        full_feedback = (
            f"{feedback}\n\n"
            f"【学习记录已更新】得分：{score}/100 · 掌握程度：{new_mastery}/5 · "
            f"下次建议复习：{next_review_date.isoformat()}"
        )
        return QuizGradeResult(
            quiz_id=quiz.id,
            poem_id=poem.id,
            poem_title=poem.title,
            quiz_type=quiz.quiz_type,
            score=score,
            is_correct=is_correct,
            expected_answer=quiz.expected_answer,
            feedback=full_feedback,
            mastery_level=new_mastery,
            next_review_date=next_review_date,
        )

    def get_review_items(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        due_only: bool = False,
    ) -> list[dict]:
        """Return user-isolated pending review items with due flag."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return []

        local_today = datetime.now(ZoneInfo(user.timezone)).date()
        rows = self.review_repo.list_pending_by_user(
            db,
            user.id,
            due_on_or_before=local_today if due_only else None,
        )
        states_by_poem = self.review_repo.list_states_by_user(db, user.id)
        items: list[dict] = []
        for rec, poem in rows:
            st = states_by_poem.get(poem.id)
            items.append(
                {
                    "review_id": rec.id,
                    "poem_id": poem.id,
                    "sequence_no": poem.sequence_no,
                    "title": poem.title,
                    "author": poem.author,
                    "review_date": rec.review_date,
                    "review_status": rec.review_status,
                    "is_due": rec.review_date <= local_today,
                    "ease_factor": st.ease_factor if st else 2.5,
                    "repetitions": st.repetitions if st else 0,
                    "interval_days": st.interval_days if st else 1,
                }
            )
        return items
