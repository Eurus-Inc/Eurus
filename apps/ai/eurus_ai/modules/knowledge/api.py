"""HTTP routes of the knowledge module. Prefixes owned: /api/v1/domains, /api/v1/graph."""

from fastapi import APIRouter

router = APIRouter(tags=["knowledge"])
