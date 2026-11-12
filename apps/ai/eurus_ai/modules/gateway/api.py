"""HTTP routes of the gateway module. Prefixes owned: /internal/v1/llm, /api/v1/models."""

from fastapi import APIRouter

router = APIRouter(tags=["gateway"])
