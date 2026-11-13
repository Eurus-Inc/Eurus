"""One conversational turn: retrieve, build a grounded prompt, stream the answer, keep the citations that were
used, store the turn. Per-stage timings are recorded on every turn."""

import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx

from eurus_ai.chassis.auth import Auth
from eurus_ai.chassis.errors import Problem
from eurus_ai.chassis.ids import uuid7
from eurus_ai.modules import gateway, retrieval

from .prompt import NO_ANSWER_TEXT, build_messages

log = logging.getLogger("eurus_ai.orchestrator")
TOP_K = 8
_MARKER = re.compile(r"\[(\d+)\]")


def _headers(auth: Auth) -> dict[str, str]:
    # The caller's own token is forwarded, so the control plane applies the same tenant and owner checks.
    return {"Authorization": f"Bearer {auth.bearer}"}


async def fetch_conversation(control: httpx.AsyncClient, auth: Auth, conversation_id: UUID) -> dict[str, Any]:
    try:
        res = await control.get(f"/api/v1/conversations/{conversation_id}", headers=_headers(auth))
    except httpx.HTTPError as exc:
        raise Problem(503, "EUR-API-0503", "The conversation service is not reachable") from exc
    if res.status_code == 404:
        raise Problem(404, "EUR-CHAT-4041", "Conversation not found")
    if res.status_code in (401, 403):
        raise Problem(res.status_code, f"EUR-API-0{res.status_code}", "Not allowed")
    if res.status_code != 200:
        raise Problem(503, "EUR-API-0503", "The conversation service failed")
    return res.json()


def _citation(index: int, chunk: retrieval.RetrievedChunk) -> dict[str, Any]:
    snippet = " ".join(chunk.content.split())
    return {
        "index": index,
        "documentId": chunk.document_id,
        "datasetId": chunk.dataset_id,
        "title": chunk.title,
        "chunkId": chunk.chunk_id,
        "snippet": snippet[:240] + ("…" if len(snippet) > 240 else ""),
        "pageFrom": chunk.page_from,
        "pageTo": chunk.page_to,
    }


async def run_turn(
    control: httpx.AsyncClient, auth: Auth, conversation: dict[str, Any], question: str
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    assert auth.tenant is not None
    started = time.perf_counter()
    message_id = str(uuid7())
    yield "turn.started", {"messageId": message_id}

    yield "status", {"stage": "retrieving"}
    chunks = await retrieval.retrieve(auth.tenant, question, conversation["datasetIds"], TOP_K)
    retrieve_ms = round((time.perf_counter() - started) * 1000)

    answer = ""
    model: str | None = None
    first_token_ms: int | None = None
    if not chunks:
        # No sources: do not ask the model; say so plainly.
        answer = NO_ANSWER_TEXT
        first_token_ms = retrieve_ms
        yield "delta", {"text": answer}
    else:
        yield "status", {"stage": "generating"}
        async for delta in gateway.chat_stream(gateway.ModelClass.CHAT_STANDARD, build_messages(question, chunks)):
            if delta.text:
                if first_token_ms is None:
                    first_token_ms = round((time.perf_counter() - started) * 1000)
                answer += delta.text
                yield "delta", {"text": delta.text}
            if delta.model:
                model = delta.model

    used = sorted({int(n) for n in _MARKER.findall(answer) if 1 <= int(n) <= len(chunks)})
    citations = [_citation(n, chunks[n - 1]) for n in used]
    for citation in citations:
        yield "citation", citation

    total_ms = round((time.perf_counter() - started) * 1000)
    meta = {
        "model": model,
        "timings": {"retrieveMs": retrieve_ms, "firstTokenMs": first_token_ms, "totalMs": total_ms},
        "chunkIds": [c.chunk_id for c in chunks],
        "groundedness": None,
    }
    try:
        res = await control.post(
            f"/internal/v1/conversations/{conversation['conversationId']}/messages",
            headers=_headers(auth),
            json={
                "user": {"content": question},
                "assistant": {"messageId": message_id, "content": answer, "citations": citations, "answerMeta": meta},
            },
        )
        res.raise_for_status()
    except httpx.HTTPError as exc:
        log.error("could not store turn: %s", exc)
        yield (
            "error",
            {
                "status": 503,
                "code": "EUR-API-0503",
                "title": "Service Unavailable",
                "detail": "The answer could not be saved to the conversation",
            },
        )
        return
    log.info("turn conversation=%s timings=%s", conversation["conversationId"], meta["timings"])
    yield "turn.completed", {"messageId": message_id, "answerMeta": meta}
