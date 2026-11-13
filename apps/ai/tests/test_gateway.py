import math

import pytest

from eurus_ai.chassis.errors import Problem
from eurus_ai.modules.gateway import Message, ModelClass, chat_stream, embed
from eurus_ai.modules.gateway.local import DIMENSIONS, NO_ANSWER, embed_text


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_embedding_is_deterministic_and_normalised():
    one = await embed(ModelClass.EMBED_DEFAULT, ["annual leave policy"])
    two = await embed(ModelClass.EMBED_DEFAULT, ["annual leave policy"])
    assert one.vectors == two.vectors
    assert one.dimensions == DIMENSIONS == len(one.vectors[0])
    assert math.isclose(sum(x * x for x in one.vectors[0]), 1.0, rel_tol=1e-9)


def test_similar_texts_score_higher_than_unrelated_ones():
    q = embed_text("how many days of annual leave do employees get")
    related = embed_text("Employees receive 25 days of annual leave each year.")
    unrelated = embed_text("The data centre cooling system uses chilled water loops.")
    assert cosine(q, related) > cosine(q, unrelated) + 0.2


async def test_an_unmapped_model_class_is_a_clear_error():
    with pytest.raises(Problem) as err:
        await embed(ModelClass.OCR, ["x"])
    assert err.value.code == "EUR-LLM-1001"


def _prompt(question: str, *sources: str) -> list[Message]:
    body = "\n".join(f'<source n="{i}" title="t">\n{s}\n</source>' for i, s in enumerate(sources, start=1))
    return [Message("user", f"<sources>\n{body}\n</sources>\n<question>{question}</question>")]


async def _run(messages):
    deltas = [d async for d in chat_stream(ModelClass.CHAT_STANDARD, messages)]
    return deltas, "".join(d.text for d in deltas)


async def test_chat_streams_in_pieces_and_ends_with_usage():
    deltas, text = await _run(_prompt("How many days of annual leave?", "Employees get 25 days of annual leave."))
    assert len([d for d in deltas if d.text]) > 3
    assert deltas[-1].usage is not None and deltas[-1].model
    assert "25 days" in text and "[1]" in text


async def test_chat_cites_the_right_source():
    _, text = await _run(
        _prompt("What is the notice period?", "Offices close at six.", "The notice period is two months for staff.")
    )
    assert "notice period is two months" in text and "[2]" in text and "[1]" not in text


async def test_chat_declines_when_nothing_matches():
    _, text = await _run(_prompt("What is the capital of France?", "Offices close at six."))
    assert text == NO_ANSWER
