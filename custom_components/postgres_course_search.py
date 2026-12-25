import json
import logging
import os
import re
import time

import psycopg
from openai import OpenAI

from langflow.custom import Component
from langflow.io import FloatInput, IntInput, MessageTextInput, Output
from langflow.schema import Message

logger = logging.getLogger(__name__)

VECTOR_DIMENSION = 1024
TABLE = "public.document_chunks"

# Upper bound for the text passed to the agent. Legal-act chunks (doc_type
# 'rla') are ~10 000 characters each, textbook chunks ~2 000, so ten accepted
# rla chunks alone would be ~100 000 characters. The limit can be changed with
# the TUTOR_MAX_CONTEXT_CHARS environment variable of the Langflow container.
DEFAULT_MAX_CONTEXT_CHARS = 30000

MAX_TITLE_LENGTH = 200
PAGES_RE = re.compile(r"^\d+(?:\s*[,\-–]\s*\d+)?$")

# document_chunks schema (database branch, database_state/setting_file.sql):
#   id bigint, doc_type doctype ('rla' | 'textbook'), content text,
#   embedding vector(1024), metadata jsonb
# metadata: {source, title, authors, pages, hierarchy{...}}. There is no
# documents table and no document_id column any more.
#
# document_id is not stored, so it is derived: the smallest chunk id among
# the chunks that have the same doc_type and metadata->'title'. The value is
# stable while the first chunk of a document exists and is only used as the
# "document_id:chunk_id" pair that the agent copies into USED_SOURCES.
#
# The nearest chunks are selected first (this keeps the HNSW index usable),
# then document_id is resolved for those few rows only. The containment
# operator (@>) is served by the GIN index idx_chunks_metadata.
SEARCH_SQL = f"""
    WITH nearest AS (
        SELECT
            c.id,
            c.doc_type,
            c.content,
            c.metadata,
            c.embedding <=> %s::vector AS distance
        FROM {TABLE} AS c
        ORDER BY c.embedding <=> %s::vector
        LIMIT %s
    )
    SELECT
        n.id,
        n.doc_type::text,
        n.content,
        n.metadata,
        n.distance,
        (
            SELECT min(d.id)
            FROM {TABLE} AS d
            WHERE d.doc_type = n.doc_type
              AND d.metadata @> jsonb_build_object(
                  'title', n.metadata -> 'title'
              )
        ) AS document_id
    FROM nearest AS n
    ORDER BY n.distance, n.id
"""


def required_setting(name: str) -> str:
    """Read a required setting from the container environment."""
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment setting {name} is missing.")
    return value


def max_context_chars() -> int:
    """Context size limit; falls back to the default on a bad value."""
    raw = os.getenv("TUTOR_MAX_CONTEXT_CHARS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_CONTEXT_CHARS
    except ValueError:
        return DEFAULT_MAX_CONTEXT_CHARS
    return value if value > 0 else DEFAULT_MAX_CONTEXT_CHARS


def extract_text(value) -> str:
    """Extract plain text from a Langflow input."""
    if isinstance(value, (list, tuple)):
        value = value[-1] if value else ""

    if hasattr(value, "text"):
        value = value.text
    elif hasattr(value, "data") and isinstance(value.data, dict):
        data = value.data
        value = (
            data.get("text")
            or data.get("content")
            or data.get("message")
            or str(data)
        )
    elif isinstance(value, dict):
        value = (
            value.get("text")
            or value.get("content")
            or value.get("message")
            or str(value)
        )

    return str(value or "").strip()


def header_value(value) -> str:
    """
    Make a value safe for the one-line chunk header.

    The header is parsed by sources_formatter.py: control characters, ';'
    (field separator) and square brackets are removed. An empty string
    means "unknown".
    """
    if value is None:
        return ""
    text = str(value)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = text.replace(";", ",")
    text = text.replace("[", "(").replace("]", ")")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TITLE_LENGTH:
        text = text[: MAX_TITLE_LENGTH - 1].rstrip() + "…"
    return text


def as_metadata(value) -> dict:
    """document_chunks.metadata as a dict (psycopg returns jsonb parsed)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def metadata_pages(metadata: dict) -> str:
    """
    metadata.pages as "N", "A,B" or "A-B" (zero-based PDF page indices,
    see dcv/vectorizers.py), or "" when missing or malformed.
    """
    pages = metadata.get("pages")
    if pages is None:
        return ""
    pages = str(pages).strip()
    return pages if PAGES_RE.match(pages) else ""


def textbook_section(metadata: dict) -> str:
    """
    Section of the textbook for the source list, from metadata.hierarchy:
    section = chapter ("1. Системный подход ..."), paragraph = the numbered
    section ("1.1. Экологическая устойчивость ..."). Case studies have the
    section "Кейс" (the title is in the paragraph) or "Кейс <название>"
    (the paragraph is then a leftover of the previous section).
    """
    hierarchy = metadata.get("hierarchy")
    if not isinstance(hierarchy, dict):
        return ""
    section = header_value(hierarchy.get("section"))
    paragraph = header_value(hierarchy.get("paragraph"))
    if section.lower().startswith("кейс"):
        if len(section) > len("Кейс"):
            return section
        return f"Кейс: {paragraph}" if paragraph else section
    return paragraph or section


def chunk_header(
    rank,
    document_id,
    chunk_id,
    distance,
    title,
    doc_type="",
    pages="",
    section="",
) -> str:
    """
    Header of one chunk passed to the agent.

    This format is a contract with sources_formatter.py (parse_header):
    change both files together. The first four fields are mandatory; the
    rest are optional and are written only when known.

    [1; document_id=1; chunk_id=57; cosine_distance=0.2871; doc_type=textbook;
     pages=12,13; document_title=Устойчивое развитие: системный подход;
     section=1.1. Экологическая устойчивость и экологические кризисы]
    """
    header = (
        f"[{rank}; document_id={document_id}; "
        f"chunk_id={chunk_id}; "
        f"cosine_distance={distance:.4f}"
    )
    for key, value in (
        ("doc_type", doc_type),
        ("pages", pages),
        ("document_title", title),
        ("section", section),
    ):
        if value:
            header += f"; {key}={value}"
    return header + "]"


def fit_context(blocks, limit):
    """
    Keep the best-ranked blocks while the total size fits into limit.
    The first block is always kept (cut if it alone exceeds the limit).
    """
    kept = []
    used = 0
    separator = len("\n\n---\n\n")
    for block in blocks:
        extra = len(block) + (separator if kept else 0)
        if kept and used + extra > limit:
            break
        if not kept and len(block) > limit:
            block = block[: max(limit - 1, 1)].rstrip() + "…"
            extra = len(block)
        kept.append(block)
        used += extra
    return kept


class PostgresCourseSearch(Component):
    display_name = "PostgreSQL Course Search"
    description = (
        "Search PostgreSQL chunks and route results by cosine distance."
    )
    icon = "Database"
    name = "PostgresCourseSearch"

    inputs = [
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="Standalone search query for the course materials.",
            required=True,
        ),
        IntInput(
            name="top_k",
            display_name="Top K",
            value=10,
            info="Maximum number of nearest chunks to inspect, from 1 to 10.",
        ),
        FloatInput(
            name="max_distance",
            display_name="Maximum Cosine Distance",
            info=(
                "Maximum accepted cosine distance. This preliminary "
                "threshold must be calibrated for the course corpus."
            ),
            value=0.5,
            required=True,
        ),
    ]

    outputs = [
        Output(
            name="sufficient_context",
            display_name="Sufficient Context",
            method="build_sufficient_context",
            types=["Message"],
            selected="Message",
            group_outputs=True,
        ),
        Output(
            name="insufficient_context",
            display_name="No Sufficient Context",
            method="build_insufficient_context",
            types=["Message"],
            selected="Message",
            group_outputs=True,
        ),
    ]

    def _search(self):
        """Retrieve chunks and filter them by cosine distance."""
        query = extract_text(self.query)

        if not query:
            raise ValueError("The search query is empty.")

        threshold = float(self.max_distance)

        if not 0.0 <= threshold <= 2.0:
            raise ValueError(
                "Maximum Cosine Distance must be between 0 and 2."
            )

        top_k = max(1, min(int(self.top_k or 6), 10))

        total_started = time.perf_counter()
        embedding_started = time.perf_counter()

        # The corpus was embedded with BAAI/bge-m3 (dcv/vectorizers.py),
        # so the query must use the same model.
        client = OpenAI(
            api_key=required_setting("TIMEWEB_AI_API_KEY"),
            base_url="https://api.timeweb.ai/v1",
        )
        response = client.embeddings.create(
            model="timeweb/bge-m3",
            input=query,
        )
        embedding = response.data[0].embedding

        if len(embedding) != VECTOR_DIMENSION:
            raise ValueError(
                f"Embedding dimension is {len(embedding)}; "
                f"expected {VECTOR_DIMENSION}."
            )

        embedding_ms = (time.perf_counter() - embedding_started) * 1000

        vector = "[" + ",".join(
            format(float(value), ".9g") for value in embedding
        ) + "]"

        db_started = time.perf_counter()

        with psycopg.connect(
            host=required_setting("DB_HOST"),
            port=int(required_setting("DB_PORT")),
            dbname=required_setting("DB_NAME"),
            user=required_setting("DB_USER"),
            password=required_setting("DB_PASSWORD"),
            connect_timeout=10,
            options="-c statement_timeout=30000",
            application_name="TutorRAG",
        ) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            rows = conn.execute(SEARCH_SQL, (vector, vector, top_k)).fetchall()

        db_ms = (time.perf_counter() - db_started) * 1000
        total_ms = (time.perf_counter() - total_started) * 1000

        accepted = []

        for rank, (
            chunk_id,
            doc_type,
            content,
            metadata,
            distance,
            document_id,
        ) in enumerate(rows, 1):
            if distance is None or not (content or "").strip():
                continue

            # pgvector may return -1e-7 for identical vectors (1 - cosine
            # similarity with rounding); do not print "-0.0000".
            distance = max(float(distance), 0.0)

            if distance <= threshold:
                metadata = as_metadata(metadata)
                doc_type = str(doc_type or "")
                header = chunk_header(
                    rank,
                    # Defensive: a chunk always has at least its own id.
                    document_id if document_id is not None else chunk_id,
                    chunk_id,
                    distance,
                    header_value(metadata.get("title")),
                    doc_type=header_value(doc_type),
                    pages=metadata_pages(metadata),
                    section=(
                        textbook_section(metadata)
                        if doc_type == "textbook"
                        else ""
                    ),
                )
                accepted.append(f"{header}\n{content}")

        found = len(accepted)
        accepted = fit_context(accepted, max_context_chars())

        logger.info(
            "Tutor RAG timings: embedding_ms=%.1f db_ms=%.1f "
            "total_ms=%.1f rows=%d accepted=%d passed=%d",
            embedding_ms,
            db_ms,
            total_ms,
            len(rows),
            found,
            len(accepted),
        )

        if accepted:
            return "CONTEXT_FOUND", "\n\n---\n\n".join(accepted)

        if rows:
            return "CONTEXT_INSUFFICIENT", ""

        return "CONTEXT_NOT_FOUND", ""

    def _route(self):
        """Run the search and exclude the unselected branch."""
        # Reuse the result if Langflow evaluates both output methods
        # on the same component instance.
        if not hasattr(self, "_course_search_result"):
            self._course_search_result = self._search()

        status, context = self._course_search_result
        self.status = status

        selected = (
            "sufficient_context"
            if status == "CONTEXT_FOUND"
            else "insufficient_context"
        )

        excluded = [
            name
            for name in ("sufficient_context", "insufficient_context")
            if name != selected
        ]

        for name in excluded:
            self.stop(name)

        self.graph.exclude_branches_conditionally(
            self._id,
            output_names=excluded,
        )

        return selected, context

    def build_sufficient_context(self) -> Message:
        selected, context = self._route()

        if selected != "sufficient_context":
            return Message(text="")

        return Message(text=context)

    def build_insufficient_context(self) -> Message:
        selected, _ = self._route()

        if selected != "insufficient_context":
            return Message(text="")

        return Message(
            text=(
                "В найденных материалах не обнаружено достаточно релевантной "
                "информации для ответа. Пришлите формулировку задания или "
                "уточните, о какой теме курса вы спрашиваете."
            )
        )
