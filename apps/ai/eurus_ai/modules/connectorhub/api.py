"""HTTP routes of the connectorhub module. Prefixes owned: /api/v1/connectors."""

from fastapi import APIRouter

router = APIRouter(tags=["connectorhub"])
