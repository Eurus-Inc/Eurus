"""The question as a vector, in one embedding space (step 8 design, section 10.2; FR-RET-008; rule R4).

The question must be embedded by the SAME model as the chunks it is compared with, or the comparison is noise. So each
group of datasets is embedded in its own locked space (`vector_space_id`), never "whatever is the default"; the gateway
refuses with "no route" rather than silently use another model.

The vector is checked before use (the right space, the right size, every number finite, not all zeros) and scaled to
length 1, as ingestion does for chunks, so cosine similarity is a plain dot product.
"""

import asyncio
import logging
import math

from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import gateway

from .deadline import Deadline
from .scope import Group

log = logging.getLogger("eurus_ai.retrieval")


class Unavailable(Exception):
    """The question could not be embedded in this space. `retryable` when trying again later may work."""

    def __init__(self, retryable: bool, retry_after_seconds: int | None = None) -> None:
        super().__init__("the question could not be embedded")
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


class DeadlineReached(Exception):
    """The search's own deadline ran out while embedding."""


def to_halfvec_text(vector: list[float]) -> str:
    """PostgreSQL's text form of a vector, '[0.1,0.2,...]'. Six significant digits are more than halfvec keeps."""
    return "[" + ",".join(f"{x:.6g}" for x in vector) + "]"


def unit_vector(vector: tuple[float, ...] | list[float], dims: int) -> list[float] | None:
    """The vector scaled to length 1, or None if it is unusable (wrong size, NaN or infinity, all zeros)."""
    if len(vector) != dims:
        return None
    total = 0.0
    for x in vector:
        if not math.isfinite(x):
            return None
        total += x * x
    if total <= 0.0:
        return None
    norm = math.sqrt(total)
    return [x / norm for x in vector]


async def embed_question(
    ctx: TenantContext,
    group: Group,
    question: str,
    *,
    deadline: Deadline,
    cap_ms: int,
    request_id: str | None,
    turn_id: str | None,
) -> list[float]:
    """The unit vector of `question` in the group's space. Raises Unavailable or DeadlineReached."""
    request = gateway.EmbedRequest(
        model_class=group.model_class,
        context=gateway.CallContext(
            tenant=ctx,
            purpose="retrieve.embed_query",
            request_id=request_id,
            dataset_ids=group.dataset_ids,
            turn_id=turn_id,
        ),
        inputs=(question,),
        input_type="query",
        vector_space_id=group.compatibility_key,
    )
    # Which limit applies is decided HERE, not after the timeout: the clock is rounded to whole milliseconds, so a wait
    # cut by the deadline may end a moment before the deadline itself and must still count as "out of time".
    deadline_bound = deadline.left_ms() <= cap_ms
    budget_s = deadline.cap_ms(cap_ms) / 1000
    try:
        async with asyncio.timeout(budget_s):
            result = await gateway.embed(request)
    except TimeoutError:
        if deadline_bound or deadline.expired():
            raise DeadlineReached() from None
        # Our own embedding limit (1.5 s) ran out but the search still has time: the provider is slow, which may pass.
        raise Unavailable(retryable=True) from None
    except gateway.GatewayError as err:
        log.warning(
            "the question could not be embedded in space %s: %s",
            group.embedding_space_id,
            err.code,
            extra={"fields": {"error_code": err.code}},
        )
        raise Unavailable(err.retryable, err.retry_after_seconds) from err
    vector = None
    if result.vector_space_id == group.compatibility_key and len(result.vectors) == 1:
        vector = unit_vector(result.vectors[0], group.dims)
    if vector is None:
        # The gateway already checks sizes and counts, so this is a gateway or provider bug: say so loudly.
        log.error("the embedding of the question in space %s is unusable", group.embedding_space_id)
        raise Unavailable(retryable=False)
    return vector
