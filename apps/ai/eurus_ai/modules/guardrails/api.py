"""HTTP routes of the guardrails module. Prefixes owned: /internal/v1/guard."""

from fastapi import APIRouter

router = APIRouter(tags=["guardrails"])
