"""Feishu Open Platform API client providing unified message sending."""

import io
import json
from dataclasses import dataclass
from typing import Any

import lark_oapi as lark
import requests
from lark_oapi.api.im.v1 import (
    CreateFileRequest,
    CreateFileRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
)

from app.core.config import Settings, get_settings
from app.core.logger import get_logger
from app.integrations.feishu.message_builder import (
    DEFAULT_MAX_TEXT_CHUNK_CHARS,
    build_text_content,
    split_text_chunks,
)

logger = get_logger(__name__)


@dataclass(slots=True)
class FeishuSendResult:
    """Normalized result of a Feishu outbound message API call."""

    success: bool
    message_id: str | None = None
    error_message: str | None = None
    is_timeout: bool = False


class FeishuClient:
    """Wrapper around official lark-oapi client for outbound messages (reused by daily push)."""

    def __init__(
        self,
        *,
        app_id: str | None = None,
        app_secret: str | None = None,
        settings: Settings | None = None,
        sdk_client: Any = None,
    ) -> None:
        cfg = settings or get_settings()
        self._app_id = (app_id if app_id is not None else cfg.feishu_app_id).strip()
        self._app_secret = (
            app_secret if app_secret is not None else cfg.feishu_app_secret
        ).strip()
        self._sdk_client = sdk_client

    def is_configured(self) -> bool:
        """Return True when Feishu App ID and App Secret are both present."""
        return bool(self._app_id and self._app_secret)

    def _get_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        if not self.is_configured():
            raise RuntimeError("FEISHU_APP_ID or FEISHU_APP_SECRET is not configured")

        self._sdk_client = (
            lark.Client.builder()
            .app_id(self._app_id)
            .app_secret(self._app_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        return self._sdk_client

    def _sanitize(self, text: str) -> str:
        if self._app_secret and self._app_secret in text:
            return text.replace(self._app_secret, "***REDACTED***")
        return text

    def send_message(
        self,
        receive_id: str,
        msg_type: str,
        content: str,
        *,
        receive_id_type: str = "open_id",
    ) -> FeishuSendResult:
        """Unified outbound message method shared by interactive replies and daily pushes."""
        try:
            client = self._get_client()
            request = (
                CreateMessageRequest.builder()
                .receive_id_type(receive_id_type)
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(receive_id)
                    .msg_type(msg_type)
                    .content(content)
                    .build()
                )
                .build()
            )
            response = client.im.v1.message.create(request)
        except Exception as exc:
            err_msg = self._sanitize(str(exc))
            is_timeout = isinstance(
                exc, (TimeoutError, requests.exceptions.Timeout)
            ) or "timed out" in err_msg.lower()
            logger.error(
                "Feishu send_message exception (receive_id=%s msg_type=%s timeout=%s): %s",
                receive_id,
                msg_type,
                is_timeout,
                err_msg,
            )
            return FeishuSendResult(
                success=False, error_message=err_msg, is_timeout=is_timeout
            )

        if not response.success():
            err_msg = self._sanitize(f"code={response.code} msg={response.msg}")
            logger.error(
                "Feishu API send failed (receive_id=%s msg_type=%s): %s",
                receive_id,
                msg_type,
                err_msg,
            )
            return FeishuSendResult(success=False, error_message=err_msg)

        msg_id = getattr(getattr(response, "data", None), "message_id", None)
        return FeishuSendResult(success=True, message_id=msg_id)

    def send_text(
        self,
        open_id: str,
        text: str,
        *,
        max_chars: int = DEFAULT_MAX_TEXT_CHUNK_CHARS,
    ) -> list[FeishuSendResult]:
        """Split long text into length-safe chunks and send sequentially to open_id."""
        chunks = split_text_chunks(text, max_chars=max_chars)
        if not chunks:
            return []

        results: list[FeishuSendResult] = []
        for chunk in chunks:
            res = self.send_message(
                receive_id=open_id,
                msg_type="text",
                content=build_text_content(chunk),
                receive_id_type="open_id",
            )
            results.append(res)
            if not res.success:
                break
        return results

    def send_card(
        self,
        open_id: str,
        card_content: str,
        *,
        fallback_text: str | None = None,
    ) -> FeishuSendResult:
        """Send an interactive card and fall back to chunked plain text on failure."""
        res = self.send_message(
            receive_id=open_id,
            msg_type="interactive",
            content=card_content,
            receive_id_type="open_id",
        )
        if res.success or not fallback_text:
            return res
        if res.is_timeout:
            logger.warning(
                "Feishu card send timed out for open_id=%s; skipping fallback to avoid duplicate delivery",
                open_id,
            )
            return res

        logger.warning(
            "Feishu card send failed for open_id=%s (%s); falling back to plain text",
            open_id,
            res.error_message,
        )
        fallback_results = self.send_text(open_id, fallback_text)
        if fallback_results and all(item.success for item in fallback_results):
            return FeishuSendResult(
                success=True,
                message_id=fallback_results[-1].message_id,
            )
        return res

    def upload_file(
        self,
        *,
        file_type: str,
        file_name: str,
        file_bytes: bytes,
        duration_ms: int | None = None,
    ) -> tuple[str | None, str | None, bool]:
        """Upload audio/file bytes to Feishu im/v1/files and return (file_key, error, is_timeout)."""
        try:
            client = self._get_client()
            body_builder = (
                CreateFileRequestBody.builder()
                .file_type(file_type)
                .file_name(file_name)
                .file(io.BytesIO(file_bytes))
            )
            if duration_ms is not None and duration_ms > 0:
                body_builder = body_builder.duration(int(duration_ms))

            request = (
                CreateFileRequest.builder()
                .request_body(body_builder.build())
                .build()
            )
            response = client.im.v1.file.create(request)
        except Exception as exc:
            err_msg = self._sanitize(str(exc))
            is_timeout = isinstance(
                exc, (TimeoutError, requests.exceptions.Timeout)
            ) or "timed out" in err_msg.lower()
            logger.error("Feishu upload_file exception (file_name=%s): %s", file_name, err_msg)
            return None, err_msg, is_timeout

        if not response.success():
            err_msg = self._sanitize(f"code={response.code} msg={response.msg}")
            logger.error("Feishu upload_file failed (file_name=%s): %s", file_name, err_msg)
            return None, err_msg, False

        file_key = getattr(getattr(response, "data", None), "file_key", None)
        if not file_key:
            return None, "Empty file_key returned by Feishu upload_file", False
        return str(file_key), None, False

    def send_audio_bytes(
        self,
        open_id: str,
        *,
        audio_bytes: bytes,
        audio_format: str,
        file_name: str,
        duration_ms: int | None = None,
    ) -> FeishuSendResult:
        """Upload audio and send as native voice bubble (opus) or file fallback (wav)."""
        is_opus = audio_format.lower() == "opus"
        upload_type = "opus" if is_opus else "stream"
        msg_type = "audio" if is_opus else "file"

        file_key, err_msg, is_timeout = self.upload_file(
            file_type=upload_type,
            file_name=file_name,
            file_bytes=audio_bytes,
            duration_ms=duration_ms if is_opus else None,
        )
        if not file_key:
            return FeishuSendResult(
                success=False,
                error_message=err_msg or "File upload failed",
                is_timeout=is_timeout,
            )

        content = json.dumps({"file_key": file_key}, ensure_ascii=False)
        return self.send_message(
            receive_id=open_id,
            msg_type=msg_type,
            content=content,
            receive_id_type="open_id",
        )
