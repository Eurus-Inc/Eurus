"""The chat contract, protocol 1, checked on its own (decision 0021, piece 9.0).

contracts/conformance/chat-turn.json holds example turns. Every frame must match its schema in
contracts/openapi/ai.yaml, every stream must follow the stream rules, and the turn.completed event example must match
contracts/events/eurus.chat.turn.completed.v1.json. The web app's tests (step 17) read the same file. The pipeline's own
output is checked against the same schemas as each piece lands (9.1-9.4).

The checker below covers the JSON Schema keywords the contract uses (type, enum, const, required, properties,
additionalProperties false, minimum, maximum, minLength, maxLength, pattern, format uuid and date-time, items,
maxItems, $ref, allOf). It is small on purpose: no new dependency for a contract lint. The round trip from a streamed
answer to the conversation store's finalize body is checked against contracts/openapi/control.yaml.
"""

import hashlib
import json
import re
from datetime import datetime

import pytest
import yaml

from .conftest import REPO

AI = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
SCHEMAS = AI["components"]["schemas"]
CONTROL = yaml.safe_load((REPO / "contracts/openapi/control.yaml").read_text())["components"]["schemas"]
PROBLEM = json.loads((REPO / "contracts/schemas/problem.schema.json").read_text())
EXAMPLES = json.loads((REPO / "contracts/conformance/chat-turn.json").read_text())
EVENT = json.loads((REPO / "contracts/events/eurus.chat.turn.completed.v1.json").read_text())
ERRORS = json.loads((REPO / "contracts/errors.json").read_text())

DATA_SCHEMA = {
    "turn.started": "TurnStarted",
    "status": "TurnStatus",
    "delta": "TurnDelta",
    "citation": "TurnCitation",
    "retract": "TurnRetract",
    "turn.completed": "TurnCompleted",
    "error": "TurnFailed",
}
TERMINAL = {"turn.completed", "error"}
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}


UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _resolve(ref: str, doc: dict) -> dict:
    if ref.endswith("problem.schema.json"):
        return PROBLEM
    assert ref.startswith("#/components/schemas/"), ref
    return doc[ref.rsplit("/", 1)[1]]


def _format_ok(value: str, fmt: str) -> bool:
    if fmt == "uuid":
        return bool(UUID.match(value))
    if fmt == "date-time":
        try:
            return "T" in value and datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
        except ValueError:
            return False
    return True  # a format the contract does not use


def _is_type(value, t: str) -> bool:
    if t == "null":
        return value is None
    if t in ("integer", "number") and isinstance(value, bool):
        return False  # in Python a bool is an int; in JSON it is not a number
    return isinstance(value, TYPES[t])


def check(value, schema: dict, path: str = "$", doc: dict = SCHEMAS) -> list[str]:
    """Every way `value` breaks `schema`, as readable messages (empty: it matches). `doc`: where `$ref`s point."""
    if "$ref" in schema:
        return check(value, _resolve(schema["$ref"], doc), path, doc)
    problems: list[str] = []
    for part in schema.get("allOf", []):
        problems += check(value, part, path, doc)
    types = schema.get("type")
    if types is not None:
        allowed = types if isinstance(types, list) else [types]
        ok = any(_is_type(value, t) for t in allowed)
        if not ok:
            return [f"{path}: {value!r} is not {allowed}"]
    if "const" in schema and value != schema["const"]:
        problems.append(f"{path}: {value!r} is not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            problems.append(f"{path}: {value!r} does not match {schema['pattern']}")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10**9):
            problems.append(f"{path}: length {len(value)} is out of range")
        if "format" in schema and not _format_ok(value, schema["format"]):
            problems.append(f"{path}: {value!r} is not a {schema['format']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < schema.get("minimum", float("-inf")) or value > schema.get("maximum", float("inf")):
            problems.append(f"{path}: {value} is out of range")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{path}: {name} is missing")
        if schema.get("additionalProperties") is False:
            problems += [f"{path}: {k} is not allowed" for k in value if k not in props]
        for k, v in value.items():
            if k in props:
                problems += check(v, props[k], f"{path}.{k}", doc)
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", 10**9):
            problems.append(f"{path}: {len(value)} items is too many")
        for i, item in enumerate(value if "items" in schema else []):
            problems += check(item, schema["items"], f"{path}[{i}]", doc)
    return problems


def released_text(frames: list[dict]) -> str:
    text = ""
    for f in frames:
        if f["event"] == "delta":
            text += f["data"]["text"]
        elif f["event"] == "retract":
            text = f["data"]["replacementText"]
    return text


CASES = EXAMPLES["cases"]


def test_the_examples_cover_every_event_and_ending():
    events = {f["event"] for c in CASES for f in c["frames"]}
    assert events == set(DATA_SCHEMA)
    persistence = {f["data"]["persistence"] for c in CASES for f in c["frames"] if f["event"] in TERMINAL}
    assert persistence == {"saved", "unconfirmed", "superseded", "none"}


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_every_frame_matches_its_schema(case):
    for f in case["frames"]:
        assert check(f["data"], SCHEMAS[DATA_SCHEMA[f["event"]]]) == [], (case["name"], f["event"])


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_every_stream_follows_the_stream_rules(case):
    frames = case["frames"]
    turn_id = frames[0]["data"]["turnId"]
    if frames[0]["data"]["replayed"]:
        # A replay is never resumed (it is asked again), so its frames carry no id that could mix with the original's.
        assert all("id" not in f for f in frames)
    else:
        # Ids are <turnId>:<seq>, seq gap-free from 1.
        assert [f["id"] for f in frames] == [f"{turn_id}:{i}" for i in range(1, len(frames) + 1)]
    # It starts with turn.started and ends with exactly one terminal event.
    assert frames[0]["event"] == "turn.started" and frames[0]["data"]["protocol"] == EXAMPLES["protocol"]
    assert frames[-1]["event"] in TERMINAL
    assert sum(f["event"] in TERMINAL for f in frames) == 1
    # Every turn id inside the data is the stream's.
    assert {f["data"]["turnId"] for f in frames if "turnId" in f["data"]} == {turn_id}
    last = frames[-1]["data"]
    if frames[-1]["event"] == "turn.completed":
        text = released_text(frames)
        # A replayed turn sends no text: the client reads the stored turn, whose hash this is.
        if not last["replayed"]:
            assert last["textSha256"] == hashlib.sha256(text.encode()).hexdigest()
            assert last["textLength"] == len(text)  # Python's len counts code points, as the contract says
        else:
            assert [f["event"] for f in frames] == ["turn.started", "turn.completed"]
            assert frames[0]["data"]["replayed"] is True
        # A citation event is sent once per cited source; the count matches (a retraction drops them).
        cited = {f["data"]["marker"] for f in frames if f["event"] == "citation"}
        if not any(f["event"] == "retract" for f in frames) and not last["replayed"]:
            assert last["citations"] == len(cited)
        if last["answerStatus"] == "no_answer":
            assert last["noAnswerReason"] is not None
        # retryAfterSeconds means "the conversation is still locked": present exactly when the save is unconfirmed.
        assert ("retryAfterSeconds" in last) == (last["persistence"] == "unconfirmed")
    else:
        assert last["code"] in ERRORS, last["code"]
        assert last["type"] == f"urn:eurus:error:{last['code']}"


def test_the_json_result_matches_its_schema():
    result = EXAMPLES["jsonResult"]
    assert check(result, SCHEMAS["TurnResult"]) == []
    assert result["textSha256"] == hashlib.sha256(result["text"].encode()).hexdigest()


def test_the_turn_record_matches_its_schema_and_the_stored_answer_the_store_shape():
    record = EXAMPLES["turnRecord"]
    assert check(record, SCHEMAS["TurnRecord"]) == []
    assert check(record["message"], CONTROL["Message"], doc=CONTROL) == []
    answered = next(c for c in CASES if c["name"] == "answered")
    assert record["turn"]["turnId"] == answered["frames"][0]["data"]["turnId"]
    assert (
        hashlib.sha256(record["message"]["text"].encode()).hexdigest() == answered["frames"][-1]["data"]["textSha256"]
    )


def _finalize_body(case: dict) -> dict:
    """What the writer sends to the conversation store for a streamed answer: the released text, and each streamed
    citation without its null fields (control.yaml, Citation)."""
    frames, last = case["frames"], case["frames"][-1]["data"]
    return {
        "writerToken": "A" * 43,
        "status": "completed",
        "text": released_text(frames),
        "answerStatus": last["answerStatus"],
        "finishReason": last["finishReason"],
        "citations": [
            {k: v for k, v in f["data"].items() if v is not None} for f in frames if f["event"] == "citation"
        ],
    }


SAVED_ANSWERS = [
    c
    for c in CASES
    if c["frames"][-1]["event"] == "turn.completed"
    and c["frames"][-1]["data"]["persistence"] == "saved"
    and not c["frames"][-1]["data"]["replayed"]
    and c["frames"][-1]["data"]["answerStatus"] is not None
]


@pytest.mark.parametrize("case", SAVED_ANSWERS, ids=[c["name"] for c in SAVED_ANSWERS])
def test_a_streamed_answer_can_be_saved_as_it_was_streamed(case):
    """The round trip: what the client saw must be what the store accepts, or every cited answer would be refused."""
    body = _finalize_body(case)
    assert check(body, CONTROL["TurnFinalize"], doc=CONTROL) == [], case["name"]
    assert hashlib.sha256(body["text"].encode()).hexdigest() == case["frames"][-1]["data"]["textSha256"]


def test_the_turn_completed_event_matches_its_schema():
    assert check(EXAMPLES["completedEvent"], EVENT) == []


def test_the_checker_finds_real_mistakes():
    """The checker itself: a contract lint that passes everything would prove nothing."""
    good = CASES[0]["frames"][-1]["data"]
    assert check({**good, "persistence": "maybe"}, SCHEMAS["TurnCompleted"])
    assert check({k: v for k, v in good.items() if k != "textSha256"}, SCHEMAS["TurnCompleted"])
    assert check({**good, "citations": True}, SCHEMAS["TurnCompleted"])  # a boolean is not an integer
    assert check({**good, "textSha256": "abc"}, SCHEMAS["TurnCompleted"])
    assert check({"text": ""}, SCHEMAS["TurnDelta"])  # deltas are never empty
    assert check({**EXAMPLES["completedEvent"], "question": "x"}, EVENT)  # events never carry text
    assert check({"turnId": "t", "persistence": "saved"}, SCHEMAS["TurnFailed"])  # the problem members are required
    assert check({**good, "turnId": "abc"}, SCHEMAS["TurnCompleted"])  # not a uuid
    citation = next(f["data"] for f in CASES[0]["frames"] if f["event"] == "citation")
    assert check({**citation, "indexedAt": "yesterday"}, SCHEMAS["TurnCitation"])  # not a date-time
    assert check({"citations": [{"documentId": citation["documentId"]}] * 51}, CONTROL["TurnFinalize"], doc=CONTROL)


def test_every_chat_code_the_contract_names_is_registered():
    text = (REPO / "contracts/openapi/ai.yaml").read_text() + (REPO / "contracts/openapi/control.yaml").read_text()
    named = set(re.findall(r"EUR-CHAT-\d{4}", text))
    assert named and named <= set(ERRORS), named - set(ERRORS)
