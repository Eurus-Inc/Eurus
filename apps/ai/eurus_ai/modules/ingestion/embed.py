"""Vectors for one batch of chunks, through the gateway (step 7 design, section 14; rule I13).

- One gateway call per batch (64 inputs), always in the dataset's locked space (`vector_space_id`), with the purpose
  "ingest.embed" and the document's job id, so usage is counted per document.
- The input is the contextual heading and the content (what the chunk is about, and what it says). Never cut: the
  chunker guarantees the size, and an input the model still refuses is a permanent failure, never a silent cut.
- A retryable gateway error (rate limit, provider down, timeout) is tried 3 times in all, waiting 2 s and then 8 s,
  or what the provider's Retry-After says (at most 60 s). Then the run raises and the outbox retries later; the
  batches already done are reused by content hash, so a retry costs nothing twice.
- A non-retryable error (no deployment serves this space, an input too large, an invalid request) fails the document:
  EUR-ING-1018.
- Every vector is checked again here: the right size, every value finite, not all zeros. Then it is L2-normalised
  (MBD §9.9.3), so cosine similarity is a plain dot product for retrieval.
"""

import asyncio
import logging
import math
from collections.abc import Sequence

from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import gateway

from .errors import PermanentFailure, TransientError
from .spaces import Space

log = logging.getLogger("eurus_ai.ingestion")


def to_halfvec_text(vector: Sequence[float]) -> str:
    """PostgreSQL's text form of a vector: '[0.1,0.2,...]'. Six significant digits are more than halfvec keeps."""
    return "[" + ",".join(f"{x:.6g}" for x in vector) + "]"


def checked_unit_vector(vector: Sequence[float], dims: int) -> list[float]:
    if len(vector) != dims:
        raise PermanentFailure("EUR-ING-1018")
    total = 0.0
    for x in vector:
        if not math.isfinite(x):
            raise PermanentFailure("EUR-ING-1018")
        total += x * x
    if total <= 0.0:
        raise PermanentFailure("EUR-ING-1018")  # a zero vector has no direction: cosine would divide by zero
    norm = math.sqrt(total)
    return [x / norm for x in vector]


async def embed_texts(
    ctx: TenantContext,
    space: Space,
    texts: list[str],
    *,
    job_id: str,
    dataset_id: str,
    retry_delays_s: tuple[float, ...],
    max_retry_after_s: float = 60.0,
) -> tuple[list[str], int]:
    """Vectors (as halfvec text) for `texts`, in order, and how many retries it took."""
    request = gateway.EmbedRequest(
        model_class=space.model_class,
        context=gateway.CallContext(
            tenant=ctx,
            purpose="ingest.embed",
            ingestion_job_id=job_id,
            dataset_ids=(dataset_id,),
            priority="background",
        ),
        inputs=tuple(texts),
        input_type="document",
        vector_space_id=space.compatibility_key,
    )
    retries = 0
    while True:
        try:
            result = await gateway.embed(request)
            break
        except gateway.GatewayError as err:
            if not err.retryable:
                log.warning("embedding refused for job %s: %s", job_id, err.code)
                raise PermanentFailure("EUR-ING-1018") from err
            if retries >= len(retry_delays_s):
                raise TransientError("EUR-ING-1017", f"the embedding service failed: {err.code}") from err
            wait = retry_delays_s[retries]
            if err.retry_after_seconds is not None:
                wait = min(max_retry_after_s, max(wait, float(err.retry_after_seconds)))
            retries += 1
            log.info("embedding retry %s for job %s after %s", retries, job_id, err.code)
            await asyncio.sleep(wait)
    if result.vector_space_id != space.compatibility_key or len(result.vectors) != len(texts):
        raise PermanentFailure("EUR-ING-1018")
    return [to_halfvec_text(checked_unit_vector(v, space.dims)) for v in result.vectors], retries
