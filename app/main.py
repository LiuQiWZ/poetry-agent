"""FastAPI application entry point and lifespan configuration."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.constants import API_V1_PREFIX
from app.core.exceptions import register_exception_handlers
from app.core.logger import get_logger, setup_logging
from app.database.connection import engine
from app.database.init_db import init_db
from app.integrations.feishu.event_handler import FeishuLongConnectionRunner
from app.scheduler.scheduler import DailyPushScheduler

logger = get_logger(__name__)


def _build_lifespan(settings: Settings):
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Initialize logging, DB, Feishu bot, and scheduler on startup; clean up on shutdown."""
        setup_logging(settings)
        init_db()
        feishu_runner = FeishuLongConnectionRunner(settings=settings)
        application.state.feishu_runner = feishu_runner
        feishu_runner.start()

        scheduler = DailyPushScheduler(settings=settings)
        application.state.scheduler = scheduler
        scheduler.start(run_recovery=True)

        logger.info(
            "Poetry Agent started (env=%s, timezone=%s)",
            settings.app_env,
            settings.app_timezone,
        )
        try:
            yield
        finally:
            scheduler.stop()
            feishu_runner.stop()
            engine.dispose()
            logger.info("Poetry Agent shut down cleanly")

    return lifespan


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = custom_settings or get_settings()
    application = FastAPI(
        title="Poetry Agent",
        description="Personal AI Tang Poetry learning assistant",
        version="0.1.0",
        debug=settings.app_debug,
        lifespan=_build_lifespan(settings),
    )
    register_exception_handlers(application)
    application.include_router(api_router, prefix=API_V1_PREFIX)
    return application


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        workers=1,
    )
