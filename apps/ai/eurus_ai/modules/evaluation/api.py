"""HTTP routes of the evaluation module. Prefixes owned: /api/v1/evaluations."""

from fastapi import APIRouter

router = APIRouter(tags=["evaluation"])
