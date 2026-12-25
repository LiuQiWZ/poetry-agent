"""Top-level API v1 router registration."""

from fastapi import APIRouter

from app.api.health import router as health_router
from app.api.poem import router as poem_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(poem_router)
