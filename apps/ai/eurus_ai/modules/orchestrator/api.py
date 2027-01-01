"""HTTP entry points of the orchestrator (MBD §17.5; decision 0020). Prefix owned: /api/v1/chat.

  POST /api/v1/chat/conversations/{conversationId}/turns   ask; the reply is streamed (SSE) or, for API callers that
                                                            accept JSON, returned whole when the turn ends
  GET  /api/v1/chat/turns/{turnId}/events                  reconnect to a turn's stream (Last-Event-ID)
  POST /api/v1/chat/turns/{turnId}:cancel                  Stop

The surface is the token's channel claim (`eurus.ctx`), never the body: a body's `client.channel` is only accepted when
it says the same. Only the caller who started a turn can read or stop it; anyone else gets 404, as if it did not exist.
Until the answer pipeline is built (step 9 piece 9.4), every turn ends with EUR-CHAT-5030 (runner.py).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from eurus_ai.chassis.auth import AuthContext, require, tenant_of
from eurus_ai.chassis.errors import Problem
from eurus_ai.chassis.ids import is_uuid

from . import errors, runtime, sse
from .front_door import cancel_turn, start_turn, status_of
from .live import LiveTurn
from .surfaces import Delivery, http_surface, spec_of
from .turns import Caller, TurnRequest, TurnResult

router = APIRouter(tags=["orchestrator"])


class TurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr  # length and blanks are checked by the front door, with the MBD's own codes


class TurnOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    cancel_on_disconnect: Annotated[StrictBool, Field(alias="cancelOnDisconnect")] = False
    locale: Annotated[StrictStr | None, Field(max_length=35)] = None


class TurnClient(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    channel: Annotated[StrictStr | None, Field(max_length=32)] = None
    client_turn_id: Annotated[UUID | None, Field(alias="clientTurnId")] = None
    timezone: Annotated[StrictStr | None, Field(max_length=64)] = None
    app_version: Annotated[StrictStr | None, Field(alias="appVersion", max_length=64)] = None


class TurnBody(BaseModel):
    """Every other option of MBD §21.14.1 is refused until the step that builds it: an unknown field is a 400."""

    model_config = ConfigDict(extra="forbid")
    input: TurnInput
    options: TurnOptions = Field(default_factory=TurnOptions)
    client: TurnClient = Field(default_factory=TurnClient)


def _bad_request(detail: str) -> Problem:
    return Problem(400, "EUR-API-0400", detail)


def _delivery(accept: str, offered: tuple[Delivery, ...]) -> Delivery:
    """`Accept` picks the delivery among the ones the surface offers. A stream is preferred when both are acceptable."""
    if "text/event-stream" in accept and "stream" in offered:
        return "stream"
    if ("application/json" in accept or "application/problem+json" in accept) and "result" in offered:
        return "result"
    wanted = " or ".join({"stream": "text/event-stream", "result": "application/json"}[d] for d in offered)
    raise Problem(415, "EUR-API-0415", f"Ask for {wanted} in Accept")


def _owned(turn_id: UUID, auth: AuthContext) -> LiveTurn:
    tenant = tenant_of(auth)
    turn = runtime.current().registry.get(str(turn_id))
    if turn is None or turn.caller.tenant.org_key != tenant.org_key or turn.caller.user_id != auth.user_id:
        raise errors.not_found()
    return turn


def _stream(turn: LiveTurn, after_seq: int) -> StreamingResponse:
    return StreamingResponse(
        sse.stream(turn, after_seq, runtime.current().settings.sse_heartbeat_s),
        media_type="text/event-stream",
        headers={**sse.HEADERS, "x-eurus-turn-id": turn.turn_id},
    )


def result_json(result: TurnResult) -> dict:
    return {
        "turnId": result.turn_id,
        "surface": str(result.surface),
        "status": result.status,
        "answerStatus": result.answer_status,
        "finishReason": result.finish_reason,
        "text": result.text,
        "citations": list(result.citations),
    }


@router.post("/api/v1/chat/conversations/{conversation_id}/turns")
async def create_turn(
    conversation_id: UUID,
    body: TurnBody,
    request: Request,
    auth: Annotated[AuthContext, Depends(require("chat.turn.create"))],
    idempotency_key: Annotated[str | None, Header(alias="idempotency-key")] = None,
):
    tenant = tenant_of(auth)
    surface = http_surface(auth.channel)
    if surface is None:
        raise errors.surface_refused("This sign-in cannot start chat turns here")
    delivery = _delivery(request.headers.get("accept", ""), spec_of(surface).deliveries)
    if body.client.channel is not None and body.client.channel != auth.channel:
        raise _bad_request("client.channel does not match the sign-in's channel")
    if not is_uuid(idempotency_key):
        raise _bad_request("The Idempotency-Key header must be a UUID")
    if body.client.client_turn_id is not None and str(body.client.client_turn_id) != idempotency_key.lower():
        raise _bad_request("client.clientTurnId must equal the Idempotency-Key")
    turn = await start_turn(
        Caller(tenant, auth.user_id, auth.roles),
        TurnRequest(
            surface=surface,
            text=body.input.text,
            # The person is part of the key until the conversation store checks ownership (piece 9.4): someone who
            # learns another member's conversation id can then never hold that conversation busy for its owner.
            session_key=f"{tenant.org_key}:{auth.user_id}:conversation:{conversation_id}",
            conversation_id=str(conversation_id),
            idempotency_key=idempotency_key.lower(),
            locale=body.options.locale,
            timezone=body.client.timezone,
            cancel_on_disconnect=body.options.cancel_on_disconnect,
            delivery=delivery,
        ),
    )
    if delivery == "stream":
        return _stream(turn, 0)
    await turn.wait_done()
    result = turn.result()
    if result.problem is not None:
        p = result.problem
        headers = {"retry-after": str(p["retryAfterSeconds"])} if "retryAfterSeconds" in p else None
        return JSONResponse(p, status_code=p["status"], media_type="application/problem+json", headers=headers)
    return JSONResponse(result_json(result), headers={"x-eurus-turn-id": turn.turn_id})


@router.get("/api/v1/chat/turns/{turn_id}/events")
async def turn_events(
    turn_id: UUID,
    auth: Annotated[AuthContext, Depends(require("chat.turn.read"))],
    last_event_id: Annotated[str | None, Header(alias="last-event-id")] = None,
):
    turn = _owned(turn_id, auth)
    return _stream(turn, sse.parse_last_event_id(turn.turn_id, last_event_id))


@router.post("/api/v1/chat/turns/{turn_id}:cancel", status_code=202)
async def cancel(turn_id: UUID, auth: Annotated[AuthContext, Depends(require("chat.turn.cancel"))]):
    turn = _owned(turn_id, auth)
    status = cancel_turn(turn, "user")
    return {"turnId": turn.turn_id, "status": status if status != "running" else status_of(turn)}
