"""Aggregate router included by the application factory."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import auth, health, ingest, items, query

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(ingest.router)
api_router.include_router(items.router)
api_router.include_router(query.router)
