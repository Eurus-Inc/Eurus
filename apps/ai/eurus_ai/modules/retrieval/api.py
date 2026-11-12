"""HTTP routes of the retrieval module. Prefixes owned: /api/v1/search, /internal/v1/retrieve."""

from fastapi import APIRouter

router = APIRouter(tags=["retrieval"])
