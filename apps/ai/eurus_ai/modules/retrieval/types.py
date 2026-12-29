"""What a search takes and what it gives back (step 8 design, sections 13 and 14.2; MBD §10.13 names).

The orchestrator (step 9) builds a RetrieveRequest and gets a RetrieveResult; the search route (api.py) builds the same
request from its JSON body and renders the same result as JSON. Plain frozen dataclasses: no database or gateway here.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from .deadline import Deadline


class NoContextReason(StrEnum):
    """Why an answer has no chunks (rule R6). A FAILURE is never one of these: it is an error code."""

    NO_READY_DOCUMENTS = "no_ready_documents"  # no requested dataset has a searchable document
    NO_CANDIDATES = "no_candidates"  # searched, and neither channel found anything
    BELOW_THRESHOLD = "below_threshold"  # found chunks, but every score is under the floor


class Availability(StrEnum):
    """Per requested dataset (MBD §9.15 names, plus `embedding_unavailable`)."""

    READY = "ready"  # visible documents, none being indexed
    PARTIALLY_READY = "partially_ready"  # visible documents, and some being indexed
    INDEXING = "indexing"  # nothing visible yet, something being indexed
    EMPTY = "empty"  # nothing visible, nothing being indexed, or an id this tenant does not have
    EMBEDDING_UNAVAILABLE = "embedding_unavailable"  # searchable, but the question could not be embedded in its space


@dataclass(frozen=True, slots=True)
class QueryText:
    """The question. Step 14 adds the extra search queries a rewrite produces; step 8 searches one text (D-8o)."""

    standalone_question: str


@dataclass(frozen=True, slots=True)
class RetrieveRequest:
    dataset_ids: tuple[str, ...]  # 1-20; the orchestrator passes the assistant's datasets
    query: QueryText
    mode: Literal["hybrid", "semantic"] = "hybrid"
    top_k: int | None = None  # None: EURUS_RETRIEVAL_TOP_K (8)
    min_relevance: float | None = None  # None: the embedding space's own floor
    document_ids: tuple[str, ...] | None = None  # can only narrow the datasets
    origin: Literal["search", "chat", "eval"] = "chat"
    turn_id: str | None = None
    deadline: Deadline | None = None  # None: now + EURUS_RETRIEVAL_TIMEOUT_MS; a later one is shortened to that


@dataclass(frozen=True, slots=True)
class ChunkScores:
    """The raw numbers behind a result, for diagnostics only. `score` on the chunk is the only relevance (rule R5)."""

    similarity: float
    dense_rank: int | None
    lexical_rank: int | None
    lex_rank: float | None  # ts_rank_cd of the lexical channel, in [0, 1) but not comparable with a cosine
    rrf: float


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    rank: int  # 1..n, in final order
    chunk_id: str
    document_id: str
    dataset_id: str
    index_version: int
    content_version: int  # `documentVersion` in citations
    title: str
    heading: str  # "title > section > subsection", as it was embedded
    section_path: tuple[str, ...]
    section_id: str | None
    seq: int  # the chunk's position in its document version (step 9 merges consecutive ones)
    page_from: int | None  # None for text and Markdown
    page_to: int | None
    page_offsets: tuple[int, ...] | None  # where each page of the range starts in `text`
    kind: Literal["text", "table", "code"]
    text: str  # the content WITHOUT the heading
    overlap_chars: int  # how many characters at the start repeat the end of the previous chunk
    score: float  # in [0, 1]
    scores: ChunkScores
    channels: tuple[str, ...]  # which channels found it: "vector", "lexical" (MBD §21 names)


@dataclass(frozen=True, slots=True)
class RetrieveResult:
    query_id: str
    strategy: Literal["hybrid", "semantic"]
    contexts: tuple[RetrievedChunk, ...]
    no_context_reason: NoContextReason | None
    dataset_availability: dict[str, Availability]
    degraded: tuple[str, ...]  # for example "space_unavailable:<embeddingSpaceId>"
    min_relevance: float | None  # the floor used (None when nothing was searched)
    latency_ms: int
    top_k: int = 8  # the topK this search used (the request's, or EURUS_RETRIEVAL_TOP_K)
    reranked: bool = False  # no reranker in step 8 (D-8q); the field exists from day one
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NeighbourRef:
    """A chunk whose neighbours step 9 wants: where it sits, so only the same document version and section match."""

    chunk_id: str
    dataset_id: str
    document_id: str
    index_version: int
    section_id: str | None
    seq: int


@dataclass(frozen=True, slots=True)
class NeighbourChunk:
    chunk_id: str
    document_id: str
    dataset_id: str
    index_version: int
    content_version: int
    title: str
    heading: str
    section_path: tuple[str, ...]
    section_id: str | None
    seq: int
    page_from: int | None
    page_to: int | None
    page_offsets: tuple[int, ...] | None
    kind: Literal["text", "table", "code"]
    text: str
    overlap_chars: int


@dataclass(frozen=True, slots=True)
class Neighbours:
    previous: NeighbourChunk | None
    next: NeighbourChunk | None
