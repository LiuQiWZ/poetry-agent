"""Feishu WebSocket long-connection listener and non-blocking event dispatcher."""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import lark_oapi as lark
import lark_oapi.ws.client as lark_ws_client_module
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logger import get_logger
from app.database.connection import SessionLocal
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.message_builder import extract_text_from_event_content
from app.integrations.tts.base import TTSClientError
from app.repositories.processed_event_repository import ProcessedEventRepository
from app.repositories.user_repository import UserRepository
from app.services.tts_service import TTSService

if TYPE_CHECKING:
    from app.agent.poetry_agent import PoetryAgent

logger = get_logger(__name__)

UNSUPPORTED_MSG_TYPE_REPLY = (
    "目前暂只支持文字消息哦，请直接发送文字提问，比如“今日学习”或“解释第二句”。"
)


class FeishuEventHandler:
    """Handles Feishu im.message.receive_v1 events with atomic dedup and background execution."""

    def __init__(
        self,
        *,
        feishu_client: FeishuClient | None = None,
        agent: "PoetryAgent | None" = None,
        session_factory: Callable[[], Session] = SessionLocal,
        event_repo: ProcessedEventRepository | None = None,
        user_repo: UserRepository | None = None,
        tts_service: TTSService | None = None,
        max_workers: int = 4,
    ) -> None:
        self.feishu_client = feishu_client or FeishuClient()
        if agent is not None:
            self.agent = agent
        else:
            from app.agent.poetry_agent import PoetryAgent

            self.agent = PoetryAgent()
        self.session_factory = session_factory
        self.event_repo = event_repo or ProcessedEventRepository()
        self.user_repo = user_repo or UserRepository()
        self.tts_service = tts_service or TTSService()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="feishu-worker"
        )

    def on_message_receive(self, data: P2ImMessageReceiveV1) -> Future[None] | None:
        """Deduplicate event synchronously and offload slow Agent/LLM work to worker pool."""
        header = getattr(data, "header", None)
        event = getattr(data, "event", None)
        event_id = getattr(header, "event_id", None) if header else None
        sender = getattr(event, "sender", None) if event else None
        message = getattr(event, "message", None) if event else None

        if not event_id or sender is None or message is None:
            logger.warning("Ignored malformed Feishu message event")
            return None

        if getattr(sender, "sender_type", None) == "app":
            return None

        sender_id = getattr(sender, "sender_id", None)
        open_id = getattr(sender_id, "open_id", None) if sender_id else None
        union_id = getattr(sender_id, "union_id", None) if sender_id else None
        if not open_id:
            logger.warning("Ignored Feishu event without sender open_id (event_id=%s)", event_id)
            return None

        # Atomic deduplication must run before scheduling background work.
        with self.session_factory() as db:
            acquired = self.event_repo.try_acquire(db, event_id)
        if not acquired:
            logger.info("Duplicate Feishu event skipped (event_id=%s)", event_id)
            return None

        message_type = getattr(message, "message_type", None) or ""
        raw_content = getattr(message, "content", None) or ""

        return self._executor.submit(
            self._process_message_task,
            event_id=event_id,
            open_id=open_id,
            union_id=union_id,
            message_type=message_type,
            raw_content=raw_content,
        )

    def _process_message_task(
        self,
        *,
        event_id: str,
        open_id: str,
        union_id: str | None,
        message_type: str,
        raw_content: str,
    ) -> None:
        """Process one deduplicated user message in a background worker thread."""
        with self.session_factory() as db:
            try:
                # Ensure user record exists & is isolated by open_id on first message.
                _, created = self.user_repo.get_or_create_by_open_id(
                    db, open_id, feishu_union_id=union_id
                )
                if created:
                    db.commit()
                    logger.info("Auto-registered new Feishu user (open_id=%s)", open_id)

                if message_type != "text":
                    send_results = self.feishu_client.send_text(
                        open_id, UNSUPPORTED_MSG_TYPE_REPLY
                    )
                    self._finalize_event_status(db, event_id, send_results)
                    return

                clean_text = extract_text_from_event_content(raw_content)
                if not clean_text:
                    self.event_repo.mark_success(db, event_id)
                    return

                agent_reply = self.agent.handle_message(
                    db, feishu_open_id=open_id, message=clean_text
                )
                send_results = self.feishu_client.send_text(open_id, agent_reply.reply)
                if (
                    agent_reply.audio_poem_id is not None
                    and send_results
                    and all(item.success for item in send_results)
                ):
                    audio_res = self._send_poem_audio(
                        db,
                        open_id=open_id,
                        poem_id=agent_reply.audio_poem_id,
                        voice_id=agent_reply.audio_voice_id,
                    )
                    if audio_res is not None:
                        send_results.append(audio_res)
                self._finalize_event_status(db, event_id, send_results)
            except Exception as exc:
                db.rollback()
                logger.exception(
                    "Failed processing Feishu event (event_id=%s open_id=%s): %s",
                    event_id,
                    open_id,
                    exc,
                )
                self.event_repo.mark_failed(db, event_id, str(exc))

    def _send_poem_audio(
        self,
        db: Session,
        *,
        open_id: str,
        poem_id: int,
        voice_id: str | None,
    ) -> Any:
        poem = self.agent.context_manager.poem_repo.get_by_id(db, poem_id)
        if poem is None:
            return None
        try:
            audio = self.tts_service.get_or_synthesize_poem_audio(
                poem, voice_id=voice_id, prefer_opus=True
            )
            res = self.feishu_client.send_audio_bytes(
                open_id,
                audio_bytes=audio.audio_bytes,
                audio_format=audio.audio_format,
                file_name=audio.file_name,
                duration_ms=audio.duration_ms,
            )
            if not res.success:
                logger.warning(
                    "Feishu audio send failed (open_id=%s poem_id=%s): %s",
                    open_id,
                    poem_id,
                    res.error_message,
                )
                self.feishu_client.send_text(
                    open_id,
                    f"语音发送暂时失败（{res.error_message or '请检查飞书 im:resource 权限'}），请先阅读上方文字内容。",
                )
            return res
        except TTSClientError as exc:
            logger.warning("TTS synthesis failed (open_id=%s poem_id=%s): %s", open_id, poem_id, exc)
            fallback = self.feishu_client.send_text(
                open_id,
                "语音合成暂时不可用或超时，请稍后再试；你可以先阅读上方诗词原文。",
            )
            return fallback[-1] if fallback else None

    def _finalize_event_status(
        self, db: Session, event_id: str, send_results: list[Any]
    ) -> None:
        if send_results and all(item.success for item in send_results):
            self.event_repo.mark_success(db, event_id)
            return

        err_msg = (
            send_results[-1].error_message
            if send_results and send_results[-1].error_message
            else "Empty or failed Feishu send response"
        )
        self.event_repo.mark_failed(db, event_id, err_msg)

    def build_dispatcher(
        self, *, encrypt_key: str = "", verification_token: str = ""
    ) -> Any:
        """Build lark-oapi EventDispatcherHandler subscribed to im.message.receive_v1."""
        return (
            lark.EventDispatcherHandler.builder(
                encrypt_key,
                verification_token,
                lark.LogLevel.WARNING,
            )
            .register_p2_im_message_receive_v1(self.on_message_receive)
            .build()
        )

    def shutdown(self) -> None:
        """Shut down background worker pool cleanly."""
        self._executor.shutdown(wait=True, cancel_futures=False)


class FeishuLongConnectionRunner:
    """Runs lark-oapi ws.Client in a dedicated daemon thread with an isolated event loop."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        handler: FeishuEventHandler | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.handler = handler or FeishuEventHandler()
        self._thread: threading.Thread | None = None
        self._thread_loop: asyncio.AbstractEventLoop | None = None
        self._ws_client: Any = None
        self._started = False
        self._stopping = False

    def is_ready_to_start(self) -> bool:
        """Check whether bot is enabled and required credentials are configured."""
        return bool(
            self.settings.feishu_bot_enabled
            and self.settings.feishu_app_id.strip()
            and self.settings.feishu_app_secret.strip()
        )

    def start(self) -> bool:
        """Start the Feishu WebSocket client in a daemon thread if configured."""
        if self._started:
            return True
        if not self.is_ready_to_start():
            logger.info(
                "Feishu long-connection bot skipped (disabled or credentials not configured)"
            )
            return False

        self._thread = threading.Thread(
            target=self._run_ws_loop,
            name="feishu-ws-client",
            daemon=True,
        )
        self._thread.start()
        self._started = True
        logger.info("Feishu long-connection thread started")
        return True

    def _run_ws_loop(self) -> None:
        """Bind a dedicated asyncio event loop to lark_oapi.ws.client and start listening."""
        thread_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(thread_loop)
        # lark_oapi.ws.client references a module-level `loop`; bind it to this thread's loop
        # so it never collides with Uvicorn's main-thread event loop.
        lark_ws_client_module.loop = thread_loop
        self._thread_loop = thread_loop

        dispatcher = self.handler.build_dispatcher(
            encrypt_key=self.settings.feishu_encrypt_key.strip(),
            verification_token=self.settings.feishu_verification_token.strip(),
        )
        self._ws_client = lark.ws.Client(
            app_id=self.settings.feishu_app_id.strip(),
            app_secret=self.settings.feishu_app_secret.strip(),
            log_level=lark.LogLevel.INFO,
            event_handler=dispatcher,
            auto_reconnect=True,
        )
        try:
            self._ws_client.start()
        except Exception as exc:
            if not self._stopping:
                logger.error("Feishu long-connection exited with error: %s", exc)
        finally:
            if not thread_loop.is_closed():
                thread_loop.close()

    def stop(self) -> None:
        """Stop the Feishu background worker pool and signal WebSocket loop shutdown."""
        self._stopping = True
        if self._thread_loop is not None and self._thread_loop.is_running():
            try:
                self._thread_loop.call_soon_threadsafe(self._thread_loop.stop)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self.handler.shutdown()
        self._started = False
        logger.info("Feishu long-connection runner stopped")
