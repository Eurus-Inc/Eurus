"""HTTP routes of the ingestion module. Prefixes owned: /api/v1/ingestion."""

from fastapi import APIRouter

router = APIRouter(tags=["ingestion"])
