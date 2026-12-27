"""The gateway's errors: the MBD catalogue codes (MBD §12.3.12), with the MBD's numbers and meanings (rule G11).

A GatewayError is a chassis Problem, so if one ever reaches an HTTP edge it renders as problem+json with no extra code.
Inside a stream the same facts travel as the final StreamError event (rule G3). The detail never quotes a prompt,
an answer or a provider's own message, which can echo the request (rule G9).
"""

from eurus_ai.chassis.errors import Problem

# code -> (HTTP status, retryable by the caller): every error code in the MBD §12.3.12 table that fails a call, so an
# adapter (step 11) or a later check can raise any of them. EUR-LLM-0017 (tool choice not honoured) is left out on
# purpose: it is a note on a successful answer, not a failure. contracts/errors.json holds the full meanings, and a
# test keeps this table and that file in step.
CODES: dict[str, tuple[int, bool]] = {
    "EUR-LLM-0001": (503, False),  # no eligible deployment (no route, or no deployment for the vector space)
    "EUR-LLM-0002": (422, False),  # a capability no eligible deployment has (tools, JSON schema, images)
    "EUR-LLM-0003": (422, False),  # no deployment inside the tenant's data boundary or compliance policy
    "EUR-LLM-0004": (402, False),  # budget or quota exhausted (until it resets)
    "EUR-LLM-0005": (429, True),  # tenant rate limit (retry after the delay)
    "EUR-LLM-0006": (429, True),  # provider rate limit after retries and failover
    "EUR-LLM-0007": (502, True),  # provider unavailable, or a broken provider answer (wrong vector count)
    "EUR-LLM-0008": (504, True),  # a time limit ran out (first token, idle or total)
    "EUR-LLM-0009": (413, False),  # the request is larger than every eligible deployment's context
    "EUR-LLM-0010": (422, False),  # structured output failed schema validation after repair
    "EUR-LLM-0012": (422, False),  # the provider's content filter blocked the request
    "EUR-LLM-0013": (424, False),  # bring-your-own-key required, but no credential is configured
    "EUR-LLM-0014": (424, False),  # the tenant's own credential was rejected by the provider
    "EUR-LLM-0015": (400, False),  # generative request without a registered prompt id and version
    "EUR-LLM-0016": (400, False),  # invalid request
    "EUR-LLM-0018": (422, False),  # batch not possible for this class or deployment
    "EUR-LLM-0019": (499, False),  # cancelled by the caller (usage records only: the caller already left)
}


class GatewayError(Problem):
    def __init__(self, code: str, detail: str, *, retry_after_seconds: int | None = None) -> None:
        status, retryable = CODES[code]
        super().__init__(status, code, detail, retry_after_seconds=retry_after_seconds)
        self.retryable = retryable


def no_route(detail: str) -> GatewayError:
    return GatewayError("EUR-LLM-0001", detail)


def not_capable(detail: str) -> GatewayError:
    return GatewayError("EUR-LLM-0002", detail)


def too_large(detail: str) -> GatewayError:
    return GatewayError("EUR-LLM-0009", detail)


def invalid(detail: str) -> GatewayError:
    return GatewayError("EUR-LLM-0016", detail)


def unavailable(detail: str) -> GatewayError:
    return GatewayError("EUR-LLM-0007", detail)


def timed_out(clock: str) -> GatewayError:
    return GatewayError("EUR-LLM-0008", f"The model did not answer in time ({clock} limit)")
