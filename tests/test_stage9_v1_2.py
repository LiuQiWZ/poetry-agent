"""Stage 9 tests: simplified SM-2 dynamic review, poet/topic & comparison, and DeepSeek TTS + opus."""

import io
import json
import shutil
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agent.poetry_agent import PoetryAgent
from app.api.poem import get_tts_service
from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.event_handler import FeishuEventHandler
from app.integrations.llm.base import BaseLLMClient, LLMMessage, LLMResponse
from app.integrations.tts.base import BaseTTSClient, TTSClientError, TTSSynthesisResult
from app.integrations.tts.deepseek import DeepSeekTTSClient
from app.models.poem import Poem
from app.models.review_state import ReviewState
from app.repositories.user_repository import UserRepository
from app.services.delivery_service import DeliveryService
from app.services.poem_service import PoemService
from app.services.review_service import ReviewService
from app.services.tts_service import TTSService


def _make_sample_wav_bytes(duration_ms: int = 400, sample_rate: int = 16000) -> bytes:
    """Create a valid minimal mono PCM WAV byte stream for testing wave/ffmpeg pipelines."""
    buf = io.BytesIO()
    num_frames = int(sample_rate * duration_ms / 1000)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * num_frames)
    return buf.getvalue()


class _RecordingLLM(BaseLLMClient):
    """Stub LLM recording prompts to verify multi-poem KB grounding."""

    def __init__(self, reply_text: str = "这是基于知识库的专题/对比回答。") -> None:
        self.reply_text = reply_text
        self.recorded_messages: list[list[LLMMessage]] = []

    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        self.recorded_messages.append(messages)
        return LLMResponse(content=self.reply_text, model="stub-stage9")


class _StubTTSClient(BaseTTSClient):
    """In-memory TTS stub counting synthesis invocations."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []
        self._wav = _make_sample_wav_bytes(duration_ms=500)

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str | None = None,
        audio_format: str = "wav",
        timeout: int | None = None,
    ) -> TTSSynthesisResult:
        self.calls.append((text, voice_id or "stella", audio_format))
        if self.fail:
            raise TTSClientError("simulated tts outage")
        return TTSSynthesisResult(
            audio_bytes=self._wav,
            audio_format=audio_format,
            voice_id=voice_id or "stella",
        )


class _FeishuAudioAndMessageStubSDK:
    """Fake lark-oapi client recording both im.v1.file.create and im.v1.message.create."""

    def __init__(self) -> None:
        self.file_uploads: list[Any] = []
        self.messages: list[Any] = []
        self.im = SimpleNamespace(
            v1=SimpleNamespace(
                file=SimpleNamespace(create=self._create_file),
                message=SimpleNamespace(create=self._create_message),
            )
        )

    def _create_file(self, request: Any) -> Any:
        self.file_uploads.append(request)
        return SimpleNamespace(
            success=lambda: True,
            code=0,
            msg="ok",
            data=SimpleNamespace(file_key=f"file_v2_{len(self.file_uploads)}"),
        )

    def _create_message(self, request: Any) -> Any:
        self.messages.append(request)
        return SimpleNamespace(
            success=lambda: True,
            code=0,
            msg="ok",
            data=SimpleNamespace(message_id=f"om_s9_{len(self.messages)}"),
        )


def _seed_poems(db: Session, count: int = 30) -> list[Poem]:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)
    return list(db.scalars(select(Poem).order_by(Poem.sequence_no.asc())).all())


def test_stage9_db_migration_old_env_and_dockerfile_ffmpeg(tmp_path: Path) -> None:
    """Pre-Stage-9 SQLite DB gains review_state via init_db cleanly; old .env works; Dockerfile has ffmpeg."""
    db_file = tmp_path / "stage8_prod.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_db_engine(db_url)
    init_db(engine)

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS review_state"))
        conn.execute(
            text(
                "INSERT INTO user (feishu_open_id, next_sequence_no, timezone, push_enabled, push_time, created_at, updated_at) "
                "VALUES ('ou_s8_user', 5, 'Asia/Singapore', 1, '08:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    assert "review_state" not in set(inspect(engine).get_table_names())
    init_db(engine)
    assert "review_state" in set(inspect(engine).get_table_names())
    with Session(engine) as session:
        user = UserRepository().get_by_open_id(session, "ou_s8_user")
        assert user is not None
        assert user.next_sequence_no == 5
    engine.dispose()

    old_env = tmp_path / ".env"
    old_env.write_text("APP_ENV=prod\nDEEPSEEK_API_KEY=sk-old\n", encoding="utf-8")
    loaded = Settings(_env_file=old_env)
    assert loaded.review_sm2_enabled is True
    assert loaded.tts_enabled is True
    assert loaded.tts_provider == "deepseek"
    assert loaded.tts_voice_id == "stella"
    assert loaded.daily_push_with_audio is False

    dockerfile_text = Path("Dockerfile").read_text(encoding="utf-8")
    assert "ffmpeg" in dockerfile_text


def test_simplified_sm2_dynamic_intervals_and_user_isolation(
    db_session: Session,
) -> None:
    """High scores expand intervals faster than borderline passes; failures reset repetitions."""
    _seed_poems(db_session, count=3)
    settings = Settings(
        _env_file=None,
        review_intervals_days=(1, 3, 7, 15),
        review_wrong_interval_days=1,
        review_sm2_enabled=True,
    )
    service = ReviewService(llm_client=_RecordingLLM(), settings=settings)
    u_high, _ = UserRepository().get_or_create_by_open_id(db_session, "ou_sm2_high")
    u_border, _ = UserRepository().get_or_create_by_open_id(db_session, "ou_sm2_border")
    db_session.commit()

    base_utc = datetime(2026, 12, 29, 1, 0, tzinfo=ZoneInfo("UTC"))
    today_sg = base_utc.astimezone(ZoneInfo("Asia/Singapore")).date()

    # High-score user: 100 -> 100 -> 100
    d1 = service.schedule_next_review(
        db_session, user=u_high, poem_id=1, is_correct=True, now_utc=base_utc, score=100
    )
    d2 = service.schedule_next_review(
        db_session, user=u_high, poem_id=1, is_correct=True, now_utc=base_utc, score=100
    )
    d3 = service.schedule_next_review(
        db_session, user=u_high, poem_id=1, is_correct=True, now_utc=base_utc, score=100
    )
    assert d1 == today_sg + timedelta(days=1)
    assert d2 == today_sg + timedelta(days=3)
    assert (d3 - today_sg).days >= 8

    # Borderline-pass user: 65 -> 65 -> 65
    b1 = service.schedule_next_review(
        db_session, user=u_border, poem_id=1, is_correct=True, now_utc=base_utc, score=65
    )
    b2 = service.schedule_next_review(
        db_session, user=u_border, poem_id=1, is_correct=True, now_utc=base_utc, score=65
    )
    b3 = service.schedule_next_review(
        db_session, user=u_border, poem_id=1, is_correct=True, now_utc=base_utc, score=65
    )
    assert b1 == today_sg + timedelta(days=1)
    assert b2 == today_sg + timedelta(days=3)
    assert (b3 - today_sg).days < (d3 - today_sg).days

    state_high = db_session.scalar(
        select(ReviewState).where(ReviewState.user_id == u_high.id, ReviewState.poem_id == 1)
    )
    state_border = db_session.scalar(
        select(ReviewState).where(ReviewState.user_id == u_border.id, ReviewState.poem_id == 1)
    )
    assert state_high is not None and state_border is not None
    assert state_high.ease_factor > state_border.ease_factor
    assert state_high.repetitions == 3

    # Failure resets repetitions to 0 and interval back to 1 day
    d_fail = service.schedule_next_review(
        db_session, user=u_high, poem_id=1, is_correct=False, now_utc=base_utc, score=0
    )
    assert d_fail == today_sg + timedelta(days=1)
    db_session.refresh(state_high)
    assert state_high.repetitions == 0

    items = service.get_review_items(db_session, feishu_open_id="ou_sm2_border")
    assert len(items) == 1
    assert items[0]["repetitions"] == 3
    assert items[0]["ease_factor"] < 2.5


def test_poet_topic_and_poem_comparison_grounding_and_search_api(
    client: TestClient, db_session: Session
) -> None:
    """Poet/theme topics and cross-poem comparisons retrieve multiple KB poems without hallucination."""
    _seed_poems(db_session, count=60)
    llm = _RecordingLLM(reply_text="已为你基于知识库整理对比与专题赏析。")
    agent = PoetryAgent(llm_client=llm)

    # 1. Poet topic: 李白专题
    r_libai = agent.handle_message(db_session, feishu_open_id="ou_topic", message="李白专题")
    assert r_libai.intent == "TOPIC_STUDY"
    assert r_libai.used_llm is True
    sys_prompt_1 = llm.recorded_messages[-1][0].content or ""
    assert "李白" in sys_prompt_1
    assert "静夜思" in sys_prompt_1

    # 2. Thematic topic: 边塞诗专题
    r_biansai = agent.handle_message(db_session, feishu_open_id="ou_topic", message="边塞诗专题")
    assert r_biansai.intent == "TOPIC_STUDY"
    sys_prompt_2 = llm.recorded_messages[-1][0].content or ""
    assert "边塞" in sys_prompt_2

    # 3. Cross-poem comparison (with one existing and one missing poem)
    r_cmp = agent.handle_message(
        db_session,
        feishu_open_id="ou_topic",
        message="对比《静夜思》和《春晓》",
    )
    assert r_cmp.intent == "COMPARE_POEMS"
    sys_prompt_3 = llm.recorded_messages[-1][0].content or ""
    assert "床前明月光" in sys_prompt_3
    assert "春眠不觉晓" in sys_prompt_3

    r_cmp_missing = agent.handle_message(
        db_session,
        feishu_open_id="ou_topic",
        message="对比《静夜思》和《根本不存在的诗》",
    )
    assert r_cmp_missing.intent == "COMPARE_POEMS"
    sys_prompt_4 = llm.recorded_messages[-1][0].content or ""
    assert "根本不存在的诗" in sys_prompt_4
    assert "未找到" in sys_prompt_4

    # 4. HTTP search query param q on GET /api/v1/poems
    resp = client.get("/api/v1/poems", params={"q": "明月"})
    assert resp.status_code == 200
    titles = [item["title"] for item in resp.json()["items"]]
    assert "静夜思" in titles


def test_deepseek_tts_client_and_ffmpeg_opus_caching_and_fallback(
    db_session: Session, tmp_path: Path
) -> None:
    """DeepSeekTTSClient handles HTTP/errors cleanly; TTSService converts WAV->OPUS and caches."""
    poems = _seed_poems(db_session, count=2)
    sample_wav = _make_sample_wav_bytes(duration_ms=450)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/tools/tts"
        body = json.loads(request.content.decode("utf-8"))
        assert body["voice_id"] == "stella"
        assert body["format"] == "wav"
        return httpx.Response(
            200,
            content=sample_wav,
            headers={"content-type": "audio/wav"},
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    ds_tts = DeepSeekTTSClient(
        api_key="sk-secret-tts",
        base_url="https://api.deepseek.com",
        http_client=mock_http,
    )
    synth = ds_tts.synthesize("床前明月光，疑是地上霜。")
    assert synth.audio_bytes == sample_wav
    assert synth.audio_format == "wav"

    # Error responses must sanitize API key
    def err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key sk-secret-tts")

    bad_http = httpx.Client(transport=httpx.MockTransport(err_handler))
    bad_tts = DeepSeekTTSClient(api_key="sk-secret-tts", http_client=bad_http)
    with pytest.raises(TTSClientError) as exc_info:
        bad_tts.synthesize("测试")
    assert "sk-secret-tts" not in str(exc_info.value)

    # Test TTSService caching + ffmpeg conversion (when ffmpeg is available) + fallback (when missing)
    stub_tts = _StubTTSClient()
    cfg = Settings(
        _env_file=None,
        tts_enabled=True,
        tts_cache_dir=str(tmp_path / "audio_cache"),
    )

    if shutil.which("ffmpeg"):
        tts_svc = TTSService(tts_client=stub_tts, settings=cfg)
        first = tts_svc.get_or_synthesize_poem_audio(poems[0], voice_id="stella", prefer_opus=True)
        assert first.audio_format == "opus"
        assert first.cache_hit is False
        assert first.duration_ms is not None and first.duration_ms >= 400
        assert len(first.audio_bytes) > 0
        assert len(stub_tts.calls) == 1

        # Second call hits disk cache without calling TTS provider again
        second = tts_svc.get_or_synthesize_poem_audio(poems[0], voice_id="stella", prefer_opus=True)
        assert second.audio_format == "opus"
        assert second.cache_hit is True
        assert len(stub_tts.calls) == 1

    # Without ffmpeg, service gracefully falls back to WAV
    no_ffmpeg_svc = TTSService(
        tts_client=_StubTTSClient(),
        settings=Settings(_env_file=None, tts_cache_dir=str(tmp_path / "audio_no_ffmpeg")),
        ffmpeg_path="",
    )
    wav_res = no_ffmpeg_svc.get_or_synthesize_poem_audio(poems[0], prefer_opus=True)
    assert wav_res.audio_format == "wav"
    assert wav_res.file_name.endswith(".wav")


def test_feishu_audio_send_event_command_daily_push_and_http_audio(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Feishu READ_ALOUD command, optional daily push audio, and HTTP /poems/{id}/audio work end-to-end."""
    poems = _seed_poems(db_session, count=2)
    sdk = _FeishuAudioAndMessageStubSDK()
    feishu = FeishuClient(app_id="cli_a", app_secret="sec_b", sdk_client=sdk)

    # 1. Direct FeishuClient upload + send for opus and wav fallback
    res_opus = feishu.send_audio_bytes(
        "ou_audio_1",
        audio_bytes=b"OggS-fake-opus",
        audio_format="opus",
        file_name="静夜思.opus",
        duration_ms=1200,
    )
    assert res_opus.success is True
    assert sdk.file_uploads[-1].request_body.file_type == "opus"
    assert sdk.file_uploads[-1].request_body.duration == 1200
    assert sdk.messages[-1].request_body.msg_type == "audio"

    res_wav = feishu.send_audio_bytes(
        "ou_audio_1",
        audio_bytes=b"RIFF-fake-wav",
        audio_format="wav",
        file_name="静夜思.wav",
        duration_ms=1200,
    )
    assert res_wav.success is True
    assert sdk.file_uploads[-1].request_body.file_type == "stream"
    assert sdk.messages[-1].request_body.msg_type == "file"

    # 2. FeishuEventHandler processing "男声朗读《静夜思》"
    engine = db_session.get_bind()
    SessionFactory = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    stub_tts = _StubTTSClient()
    tts_cfg = Settings(
        _env_file=None,
        tts_enabled=True,
        tts_cache_dir=str(tmp_path / "feishu_audio"),
    )
    tts_svc = TTSService(tts_client=stub_tts, settings=tts_cfg)
    handler = FeishuEventHandler(
        feishu_client=feishu,
        agent=PoetryAgent(llm_client=_RecordingLLM()),
        session_factory=SessionFactory,
        tts_service=tts_svc,
    )
    event_payload = P2ImMessageReceiveV1(
        {
            "header": {"event_id": "evt_audio_001", "event_type": "im.message.receive_v1"},
            "event": {
                "sender": {
                    "sender_type": "user",
                    "sender_id": {"open_id": "ou_audio_user"},
                },
                "message": {
                    "message_id": "om_in_1",
                    "message_type": "text",
                    "content": json.dumps({"text": "男声朗读《静夜思》"}, ensure_ascii=False),
                },
            },
        }
    )
    msg_before = len(sdk.messages)
    fut = handler.on_message_receive(event_payload)
    assert fut is not None
    fut.result(timeout=5)
    handler.shutdown()

    assert len(sdk.messages) == msg_before + 2
    assert sdk.messages[-2].request_body.msg_type == "text"
    expected_msg_type = "audio" if shutil.which("ffmpeg") else "file"
    assert sdk.messages[-1].request_body.msg_type == expected_msg_type
    assert stub_tts.calls[-1][1] == "tide"

    # 3. Optional daily push with audio enabled (even if TTS fails, daily card remains SENT)
    user, _ = UserRepository().get_or_create_by_open_id(
        db_session, "ou_daily_audio", timezone="Asia/Singapore", push_time="08:00"
    )
    db_session.commit()
    daily_cfg = Settings(
        _env_file=None,
        daily_push_enabled=True,
        daily_push_with_audio=True,
        tts_enabled=True,
        tts_cache_dir=str(tmp_path / "daily_audio"),
    )
    failing_tts_svc = TTSService(tts_client=_StubTTSClient(fail=True), settings=daily_cfg)
    delivery = DeliveryService(
        feishu_client=feishu,
        settings=daily_cfg,
        tts_service=failing_tts_svc,
    )
    outcome = delivery.deliver_daily_poem_for_user(
        db_session,
        user,
        now_utc=datetime(2026, 12, 29, 0, 5, tzinfo=timezone.utc),
    )
    assert outcome.status == "SENT"

    # 4. HTTP GET /api/v1/poems/{id}/audio
    client.app.dependency_overrides[get_tts_service] = lambda: tts_svc
    try:
        audio_resp = client.get(f"/api/v1/poems/{poems[0].id}/audio")
        assert audio_resp.status_code == 200
        assert len(audio_resp.content) > 0
        assert audio_resp.headers["X-Poem-Id"] == str(poems[0].id)
        assert audio_resp.headers["X-Audio-Format"] in ("opus", "wav")
    finally:
        client.app.dependency_overrides.pop(get_tts_service, None)
