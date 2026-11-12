"""HTTP routes of the orchestrator module. Prefixes owned: /api/v1/chat."""

from fastapi import APIRouter

router = APIRouter(tags=["orchestrator"])
