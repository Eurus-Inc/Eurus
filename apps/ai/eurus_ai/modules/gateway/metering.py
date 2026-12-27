"""One usage record per provider attempt, whatever happens (rule G4; MBD §12.11 `UsageRecord`; decision D-6h).

Real providers bill for tokens already streamed, so a stream that is cancelled, times out or fails half-way must still
leave a record. The runner therefore writes the record in a `finally` block, once (a guard makes a second write
impossible). The record never holds prompt, answer or document text (rule G9): only ids, counts, times and codes.

Where records go is a `UsageSink`. Step 6 logs one structured line per record; step 11 adds the `usage_records` table
in the tenant schema with an outbox event `eurus.llm.usage.recorded.v1` in the same transaction. A failing sink never
fails the call: the record is logged at error and the answer continues.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol

from .types import CallContext, Deployment, ModelClass, Usage

log = logging.getLogger("eurus_ai.gateway.usage")

Outcome = Literal["success", "error", "timeout", "cancelled"]


@dataclass(frozen=True, slots=True)
class UsageRecord:
    usage_id: str
    org_key: str
    occurred_at: str
    request_id: str | None
    operation: Literal["chat", "embeddings"]
    purpose: str
    model_class: ModelClass
    deployment_id: str
    provider_id: str
    model_key: str
    region: str
    data_boundary: str
    attempt: int
    usage: Usage
    total_ms: int
    ttft_ms: int | None
    outcome: Outcome
    finish_reason: str | None
    error_code: str | None
    cancel_reason: str | None
    deadline: str | None
    translation_notes: tuple[str, ...]
    context: CallContext = field(repr=False)
    credential_mode: str = "platform"
    cost_amount: float = 0.0
    currency: str = "USD"
    price_table_version: str | None = None
    is_fallback: bool = False

    def to_dict(self) -> dict:
        """The MBD's camelCase shape (§12.11.1), as the ledger table and the analytics event will carry it."""
        c = self.context
        return {
            "usageId": self.usage_id,
            "orgKey": self.org_key,
            "occurredAt": self.occurred_at,
            "requestId": self.request_id,
            "operation": self.operation,
            "purpose": self.purpose,
            "prompt": {"promptId": c.prompt_id, "promptVersion": c.prompt_version},
            "modelClass": self.model_class.value,
            "deployment": {
                "deploymentId": self.deployment_id,
                "providerId": self.provider_id,
                "modelKey": self.model_key,
                "region": self.region,
                "dataBoundary": self.data_boundary,
            },
            "credentialMode": self.credential_mode,
            "attempt": self.attempt,
            "isFallback": self.is_fallback,
            "subject": {
                "assistantId": c.assistant_id,
                "datasetIds": list(c.dataset_ids),
                "domainId": c.domain_id,
                "conversationId": c.conversation_id,
                "turnId": c.turn_id,
                "sessionNo": c.session_no,
                "runId": c.run_id,
                "workflowId": c.workflow_id,
                "ingestionJobId": c.ingestion_job_id,
                "evalRunId": c.eval_run_id,
            },
            "actor": {"userId": c.tenant.user_id},
            "channel": c.channel,
            "tokens": {
                "input": self.usage.input_tokens,
                "cachedInput": self.usage.cached_input_tokens,
                "cacheWrite": self.usage.cache_write_tokens,
                "output": self.usage.output_tokens,
                "reasoning": self.usage.reasoning_tokens,
                "estimated": self.usage.estimated,
            },
            "cost": {
                "amount": self.cost_amount,
                "currency": self.currency,
                "priceTableVersion": self.price_table_version,
                "billedTo": "platform",
            },
            "latency": {"totalMs": self.total_ms, "ttftMs": self.ttft_ms},
            "outcome": {
                "status": self.outcome,
                "finishReason": self.finish_reason,
                "errorCode": self.error_code,
                "cancelReason": self.cancel_reason,
                "deadline": self.deadline,
            },
            "translationNotes": list(self.translation_notes),
        }


class UsageSink(Protocol):
    def record(self, rec: UsageRecord) -> None: ...


class LogSink:
    """Step 6: one structured log line per record (allow-listed fields only; no text of the call)."""

    def record(self, rec: UsageRecord) -> None:
        log.info(
            "model call %s",
            rec.outcome,
            extra={
                "fields": {
                    "usage_id": rec.usage_id,
                    "model_class": rec.model_class.value,
                    "deployment": rec.deployment_id,
                    "purpose": rec.purpose,
                    "outcome": rec.outcome,
                    "input_tokens": rec.usage.input_tokens,
                    "output_tokens": rec.usage.output_tokens,
                    "latency_ms": rec.total_ms,
                    "ttft_ms": rec.ttft_ms,
                    "error_code": rec.error_code,
                }
            },
        )


class MemorySink:
    """For tests: keeps every record, so a test can assert exactly what was metered."""

    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    def record(self, rec: UsageRecord) -> None:
        self.records.append(rec)


class Meter:
    """Writes one attempt's record exactly once, and never lets the sink break the call."""

    def __init__(self, sink: UsageSink) -> None:
        self._sink = sink

    def write(self, rec: UsageRecord) -> None:
        try:
            self._sink.record(rec)
        except Exception as err:  # noqa: BLE001 - the answer matters more than the bookkeeping
            log.error("usage record %s could not be written: %s", rec.usage_id, type(err).__name__)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def record_for(
    *,
    usage_id: str,
    ctx: CallContext,
    operation: Literal["chat", "embeddings"],
    model_class: ModelClass,
    dep: Deployment,
    attempt: int,
    usage: Usage,
    total_ms: int,
    ttft_ms: int | None,
    outcome: Outcome,
    finish_reason: str | None = None,
    error_code: str | None = None,
    cancel_reason: str | None = None,
    deadline: str | None = None,
    translation_notes: tuple[str, ...] = (),
) -> UsageRecord:
    return UsageRecord(
        usage_id=usage_id,
        org_key=ctx.tenant.org_key,
        occurred_at=now_iso(),
        request_id=ctx.request_id,
        operation=operation,
        purpose=ctx.purpose,
        model_class=model_class,
        deployment_id=dep.deployment_id,
        provider_id=dep.provider_id,
        model_key=dep.model_key,
        region=dep.region,
        data_boundary=dep.data_boundary,
        attempt=attempt,
        usage=usage,
        total_ms=total_ms,
        ttft_ms=ttft_ms,
        outcome=outcome,
        finish_reason=finish_reason,
        error_code=error_code,
        cancel_reason=cancel_reason,
        deadline=deadline,
        translation_notes=translation_notes,
        context=ctx,
    )
