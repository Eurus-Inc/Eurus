"""POST /api/v1/chat/conversations/{conversationId}/turns, answered as a Server-Sent Events stream."""

from typing import Annotated
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from eurus_ai.chassis.auth import Auth, tenant_auth

from .service import fetch_conversation, run_turn
from .sse import HEADERS, stream

router = APIRouter(tags=["orchestrator"])


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)


@router.post("/api/v1/chat/conversations/{conversation_id}/turns")
async def turn(
    conversation_id: UUID,
    body: TurnRequest,
    request: Request,
    auth: Annotated[Auth, Depends(tenant_auth())],
) -> StreamingResponse:
    control: httpx.AsyncClient = request.app.state.control
    # Checked before the stream starts, so a missing or foreign conversation is a plain 404 problem response.
    conversation = await fetch_conversation(control, auth, conversation_id)
    events = run_turn(control, auth, conversation, body.message)
    return StreamingResponse(stream(events, str(uuid4())), media_type="text/event-stream", headers=HEADERS)
