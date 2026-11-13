"""POST /api/v1/search."""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from eurus_ai.chassis.auth import Auth, tenant_auth

from .service import retrieve

router = APIRouter(tags=["retrieval"])


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2000)
    datasetIds: list[UUID] = Field(min_length=1, max_length=20)
    topK: int = Field(default=8, ge=1, le=30)


def _camel(item: dict) -> dict:
    parts = item.copy()
    return {
        "chunkId": parts["chunk_id"],
        "documentId": parts["document_id"],
        "datasetId": parts["dataset_id"],
        "title": parts["title"],
        "content": parts["content"],
        "heading": parts["heading"],
        "pageFrom": parts["page_from"],
        "pageTo": parts["page_to"],
        "score": parts["score"],
    }


@router.post("/api/v1/search")
async def search(body: SearchRequest, auth: Annotated[Auth, Depends(tenant_auth())]) -> dict:
    assert auth.tenant is not None
    chunks = await retrieve(auth.tenant, body.query, body.datasetIds, body.topK)
    return {"items": [_camel(asdict(c)) for c in chunks]}
