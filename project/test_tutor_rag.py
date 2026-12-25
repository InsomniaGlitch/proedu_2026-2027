"""Tests of the Tutor RAG components against the document_chunks schema of
the `database` branch (doc_type, content, embedding, metadata; no documents).

Run from the repo root:

    python -m unittest project.test_tutor_rag

The unit tests need neither Langflow, PostgreSQL nor network: Langflow is
replaced by stubs and the database/embedding calls by fakes. The tests of the
real SQL run only when TEST_RAG_DSN points to a database restored from
database_state/sustainability_course_db.dump (read-only; nothing is written):

    TEST_RAG_DSN=postgresql://postgres:pw@localhost:5432/sustainability_course_db \
        python -m unittest project.test_tutor_rag
"""
import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
COMPONENTS = ROOT / "custom_components"
FLOW = ROOT / "flows" / "tutor-flow.json"
DIMENSION = 1024


def langflow_stubs() -> dict:
    """Minimal stand-ins for the langflow modules imported by components."""

    class Component:
        def __init__(self, **kwargs):
            self.status = None
            self.stopped = []
            self.excluded = []
            self._id = "component-id"
            self.graph = types.SimpleNamespace(
                exclude_branches_conditionally=lambda _id, output_names: self.excluded.extend(
                    output_names
                )
            )
            self.__dict__.update(kwargs)

        def stop(self, name):
            self.stopped.append(name)

    class Message:
        def __init__(self, text=""):
            self.text = text

    def declaration(**kwargs):
        return kwargs

    custom = types.ModuleType("langflow.custom")
    custom.Component = Component
    io = types.ModuleType("langflow.io")
    for name in ("FloatInput", "IntInput", "MessageTextInput", "Output"):
        setattr(io, name, declaration)
    schema = types.ModuleType("langflow.schema")
    schema.Message = Message
    root = types.ModuleType("langflow")
    root.custom, root.io, root.schema = custom, io, schema
    return {
        "langflow": root,
        "langflow.custom": custom,
        "langflow.io": io,
        "langflow.schema": schema,
    }


def load_component(filename: str):
    """Import custom_components/<filename> without Langflow installed."""
    modules = langflow_stubs()
    for name, attributes in (("psycopg", ("connect",)), ("openai", ("OpenAI",))):
        try:
            __import__(name)
        except ImportError:
            stub = types.ModuleType(name)
            for attribute in attributes:
                setattr(stub, attribute, None)
            modules[name] = stub
    spec = importlib.util.spec_from_file_location(
        f"tutor_component_{Path(filename).stem}", COMPONENTS / filename
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


search = load_component("postgres_course_search.py")
formatter = load_component("sources_formatter.py")


def unit_vector(position: int) -> list:
    vector = [0.0] * DIMENSION
    vector[position] = 1.0
    return vector


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return self.rows


class FakeOpenAI:
    dimension = DIMENSION
    requests = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.embeddings = types.SimpleNamespace(create=self.create)

    def create(self, model, input):
        FakeOpenAI.requests.append((model, input, self.kwargs))
        embedding = unit_vector(0)[: self.dimension]
        data = [types.SimpleNamespace(embedding=embedding)]
        return types.SimpleNamespace(data=data)


TEXTBOOK_META = {
    "pages": "12,13",
    "title": "Устойчивое развитие: системный подход",
    "source": "library",
    "authors": ["Орешкина Т. А."],
    "hierarchy": {
        "section": "1. Системный подход к глобальным проблемам",
        "paragraph": "1.1. Экологическая устойчивость и экологические кризисы",
    },
}
ACT_META = {
    "pages": "16-18",
    "title": "Информационное письмо Банка России от 12.07.2021 № ИН-06-28_49",
    "source": "legal_acts",
    "authors": None,
    "hierarchy": {"chapter": "5. Состав нефинансовой информации"},
}


class HelperTests(unittest.TestCase):
    def test_header_value_is_one_safe_line(self):
        value = search.header_value("  A;\n[B]\tC  ")
        self.assertEqual(value, "A, (B) C")
        self.assertEqual(search.header_value(None), "")
        self.assertEqual(len(search.header_value("я" * 500)), search.MAX_TITLE_LENGTH)

    def test_metadata_pages_accepts_only_known_formats(self):
        for raw, expected in (
            ("12", "12"),
            ("12,13", "12,13"),
            ("3-7", "3-7"),
            (5, "5"),
            (None, ""),
            ("", ""),
            ("1;2", ""),
            ("abc", ""),
            ("1,2,3", ""),
        ):
            self.assertEqual(search.metadata_pages({"pages": raw}), expected, raw)

    def test_as_metadata(self):
        self.assertEqual(search.as_metadata({"a": 1}), {"a": 1})
        self.assertEqual(search.as_metadata('{"a": 1}'), {"a": 1})
        self.assertEqual(search.as_metadata("[1]"), {})
        self.assertEqual(search.as_metadata("not json"), {})
        self.assertEqual(search.as_metadata(None), {})

    def test_textbook_section(self):
        def section(**hierarchy):
            return search.textbook_section({"hierarchy": hierarchy})

        self.assertEqual(
            section(section="1. Глава", paragraph="1.1. Параграф"), "1.1. Параграф"
        )
        self.assertEqual(section(section="Введение", paragraph=None), "Введение")
        self.assertEqual(
            section(section="Кейс", paragraph="Стратегия ПАО Сбербанк"),
            "Кейс: Стратегия ПАО Сбербанк",
        )
        # The paragraph of a named case is a leftover of the previous section.
        self.assertEqual(
            section(section="Кейс Разработка ESG-модели", paragraph="4.3. Отчётность"),
            "Кейс Разработка ESG-модели",
        )
        self.assertEqual(section(section="Кейс", paragraph=None), "Кейс")
        self.assertEqual(search.textbook_section({}), "")
        self.assertEqual(search.textbook_section({"hierarchy": "x"}), "")

    def test_chunk_header_format(self):
        header = search.chunk_header(
            1, 1, 57, 0.28714, "Название", doc_type="textbook", pages="12,13",
            section="1.1. Раздел",
        )
        self.assertEqual(
            header,
            "[1; document_id=1; chunk_id=57; cosine_distance=0.2871; "
            "doc_type=textbook; pages=12,13; document_title=Название; "
            "section=1.1. Раздел]",
        )
        # Previous call signature still works; empty optional fields are skipped.
        self.assertEqual(
            search.chunk_header(2, 3, 4, 0.5, ""),
            "[2; document_id=3; chunk_id=4; cosine_distance=0.5000]",
        )

    def test_fit_context(self):
        blocks = ["a" * 10, "b" * 10, "c" * 10]
        self.assertEqual(search.fit_context(blocks, 1000), blocks)
        # 10 + separator(7) + 10 = 27 fits into 30, the third block does not.
        self.assertEqual(search.fit_context(blocks, 30), blocks[:2])
        # The first block is always kept, cut to the limit.
        cut = search.fit_context(["x" * 100], 20)
        self.assertEqual(len(cut), 1)
        self.assertLessEqual(len(cut[0]), 20)
        self.assertEqual(search.fit_context([], 20), [])

    def test_max_context_chars_env(self):
        with patch.dict(os.environ, {"TUTOR_MAX_CONTEXT_CHARS": "1234"}):
            self.assertEqual(search.max_context_chars(), 1234)
        for bad in ("", "abc", "0", "-5"):
            with patch.dict(os.environ, {"TUTOR_MAX_CONTEXT_CHARS": bad}):
                self.assertEqual(
                    search.max_context_chars(), search.DEFAULT_MAX_CONTEXT_CHARS
                )

    def test_sql_matches_new_schema(self):
        sql = search.SEARCH_SQL
        self.assertIn("public.document_chunks", sql)
        self.assertIn("<=>", sql)
        self.assertIn("doc_type", sql)
        self.assertIn("metadata", sql)
        # The old schema: documents table and document_chunks.document_id.
        self.assertNotIn("documents", sql)
        self.assertNotIn("c.document_id", sql)
        self.assertNotIn("filename", sql)
        # Three parameters: two vectors and the limit.
        self.assertEqual(sql.count("%s"), 3)


class SearchTests(unittest.TestCase):
    def setUp(self):
        FakeOpenAI.requests = []
        FakeOpenAI.dimension = DIMENSION
        environment = patch.dict(
            os.environ,
            {
                "TIMEWEB_AI_API_KEY": "key",
                "DB_HOST": "db",
                "DB_PORT": "5432",
                "DB_NAME": "sustainability_course_db",
                "DB_USER": "reader",
                "DB_PASSWORD": "secret",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.openai = patch.object(search, "OpenAI", FakeOpenAI)
        self.openai.start()
        self.addCleanup(self.openai.stop)

    def run_search(self, rows, top_k=10, max_distance=0.5, query="Что такое ESG?"):
        connection = FakeConnection(rows)
        component = search.PostgresCourseSearch(
            query=query, top_k=top_k, max_distance=max_distance
        )
        with patch.object(search.psycopg, "connect", return_value=connection) as connect:
            result = component._search()
        return result, connection, connect

    def test_found_builds_headers_with_metadata(self):
        rows = [
            (57, "textbook", "Текст учебника", TEXTBOOK_META, 0.21, 1),
            (210, "rla", "Текст акта", ACT_META, 0.34, 202),
        ]
        (status, context), connection, connect = self.run_search(rows)
        self.assertEqual(status, "CONTEXT_FOUND")
        first, second = context.split("\n\n---\n\n")
        self.assertEqual(
            first,
            "[1; document_id=1; chunk_id=57; cosine_distance=0.2100; "
            "doc_type=textbook; pages=12,13; "
            "document_title=Устойчивое развитие: системный подход; "
            "section=1.1. Экологическая устойчивость и экологические кризисы]\n"
            "Текст учебника",
        )
        self.assertEqual(
            second,
            "[2; document_id=202; chunk_id=210; cosine_distance=0.3400; "
            "doc_type=rla; pages=16-18; document_title=Информационное письмо "
            "Банка России от 12.07.2021 № ИН-06-28_49]\nТекст акта",
        )

        # Query: Timeweb bge-m3 embedding, read-only transaction, 3 parameters.
        self.assertEqual(FakeOpenAI.requests[0][0], "timeweb/bge-m3")
        self.assertEqual(FakeOpenAI.requests[0][1], "Что такое ESG?")
        self.assertEqual(connect.call_args.kwargs["dbname"], "sustainability_course_db")
        self.assertEqual(connection.calls[0][0], "SET TRANSACTION READ ONLY")
        sql, params = connection.calls[1]
        self.assertEqual(sql, search.SEARCH_SQL)
        vector, same_vector, limit = params
        self.assertEqual(vector, same_vector)
        self.assertTrue(vector.startswith("[1,0,0") and vector.endswith("0]"))
        self.assertEqual(vector.count(","), DIMENSION - 1)
        self.assertEqual(limit, 10)

    def test_header_round_trips_through_formatter(self):
        rows = [(57, "textbook", "Текст", TEXTBOOK_META, 0.21, 1)]
        (_, context), _, _ = self.run_search(rows)
        allowed, chunks = formatter.collect_headers(context)
        self.assertEqual(allowed, {("1", "57")})
        info = chunks[("1", "57")]
        self.assertEqual(info["doc_type"], "textbook")
        self.assertEqual(info["pages"], (12, 13))
        self.assertEqual(
            info["section"],
            "1.1. Экологическая устойчивость и экологические кризисы",
        )
        self.assertEqual(info["title"], TEXTBOOK_META["title"])

    def test_distance_threshold_and_statuses(self):
        rows = [
            (1, "textbook", "близко", TEXTBOOK_META, 0.30, 1),
            (2, "textbook", "далеко", TEXTBOOK_META, 0.80, 1),
        ]
        (status, context), _, _ = self.run_search(rows, max_distance=0.5)
        self.assertEqual(status, "CONTEXT_FOUND")
        self.assertIn("близко", context)
        self.assertNotIn("далеко", context)

        (status, context), _, _ = self.run_search(rows, max_distance=0.1)
        self.assertEqual((status, context), ("CONTEXT_INSUFFICIENT", ""))

        (status, context), _, _ = self.run_search([])
        self.assertEqual((status, context), ("CONTEXT_NOT_FOUND", ""))

    def test_missing_title_metadata_and_document_id(self):
        rows = [(9, "textbook", "Текст", {}, 0.1, None), (10, "rla", "Акт", None, 0.2, 5)]
        (status, context), _, _ = self.run_search(rows)
        self.assertEqual(status, "CONTEXT_FOUND")
        first, second = context.split("\n\n---\n\n")
        # No document_id from SQL: the chunk id is used, the header stays valid.
        self.assertTrue(first.startswith("[1; document_id=9; chunk_id=9; "))
        self.assertTrue(second.startswith("[2; document_id=5; chunk_id=10; "))
        allowed, _ = formatter.collect_headers(context)
        self.assertEqual(allowed, {("9", "9"), ("5", "10")})

    def test_blank_content_is_skipped(self):
        rows = [(1, "textbook", "   ", TEXTBOOK_META, 0.1, 1)]
        (status, _), _, _ = self.run_search(rows)
        self.assertEqual(status, "CONTEXT_INSUFFICIENT")

    def test_top_k_is_clamped(self):
        _, connection, _ = self.run_search([], top_k=50)
        self.assertEqual(connection.calls[1][1][2], 10)
        _, connection, _ = self.run_search([], top_k=-3)
        self.assertEqual(connection.calls[1][1][2], 1)

    def test_context_is_limited(self):
        rows = [
            (1, "rla", "а" * 400, ACT_META, 0.1, 1),
            (2, "rla", "б" * 400, ACT_META, 0.2, 1),
            (3, "rla", "в" * 400, ACT_META, 0.3, 1),
        ]
        with patch.dict(os.environ, {"TUTOR_MAX_CONTEXT_CHARS": "1200"}):
            (_, context), _, _ = self.run_search(rows)
        self.assertIn("а" * 400, context)
        self.assertIn("б" * 400, context)
        self.assertNotIn("в" * 400, context)

    def test_errors(self):
        with self.assertRaises(ValueError):
            self.run_search([], query="   ")
        with self.assertRaises(ValueError):
            self.run_search([], max_distance=3)
        FakeOpenAI.dimension = 768
        with self.assertRaisesRegex(ValueError, "768"):
            self.run_search([])
        FakeOpenAI.dimension = DIMENSION
        with patch.dict(os.environ, {"DB_HOST": ""}):
            with self.assertRaisesRegex(RuntimeError, "DB_HOST"):
                self.run_search([])

    def test_routing(self):
        rows = [(1, "textbook", "Текст", TEXTBOOK_META, 0.1, 1)]
        component = search.PostgresCourseSearch(query="q", top_k=10, max_distance=0.5)
        with patch.object(search.psycopg, "connect", return_value=FakeConnection(rows)):
            found = component.build_sufficient_context()
            empty = component.build_insufficient_context()
        self.assertIn("Текст", found.text)
        self.assertEqual(empty.text, "")
        self.assertEqual(component.status, "CONTEXT_FOUND")
        self.assertEqual(component.stopped, ["insufficient_context", "insufficient_context"])

        component = search.PostgresCourseSearch(query="q", top_k=10, max_distance=0.5)
        with patch.object(search.psycopg, "connect", return_value=FakeConnection([])):
            message = component.build_insufficient_context()
        self.assertIn("не обнаружено достаточно релевантной", message.text)
        self.assertEqual(component.status, "CONTEXT_NOT_FOUND")


def header(rank, document_id, chunk_id, **fields):
    parts = [f"{rank}", f"document_id={document_id}", f"chunk_id={chunk_id}",
             "cosine_distance=0.2000"]
    parts += [f"{key}={value}" for key, value in fields.items() if value]
    return "[" + "; ".join(parts) + "]"


SECTION_11 = "1.1. Экологическая устойчивость и экологические кризисы"
SECTION_13 = "1.3. Вызовы антропоцена"
ACT_TITLE = "Информационное письмо Банка России от 12.07.2021 № ИН-06-28_49"
LAW_TITLE = "Федеральный закон от 02.07.2021 № 296-ФЗ «Об ограничении выбросов парниковых газов»"
BOOK = "Устойчивое развитие: системный подход"


def build_context(*chunks):
    return "\n\n---\n\n".join(f"{item}\nТекст" for item in chunks)


class FormatterTests(unittest.TestCase):
    def format(self, answer, context):
        component = formatter.SourcesFormatter(answer=answer, context=context)
        message = component.build_response()
        return message.text, component.status

    def test_parse_header_new_and_old_formats(self):
        context = build_context(
            header(1, 1, 57, doc_type="textbook", pages="12,13",
                   document_title=BOOK, section=SECTION_11),
            "[2; document_id=3; chunk_id=100; cosine_distance=0.2149; "
            f"document_title={SECTION_13}]",
            "[3; document_id=4; chunk_id=7; cosine_distance=0.3]",
        )
        allowed, chunks = formatter.collect_headers(context)
        self.assertEqual(allowed, {("1", "57"), ("3", "100"), ("4", "7")})
        self.assertEqual(chunks[("3", "100")]["title"], SECTION_13)
        self.assertEqual(chunks[("3", "100")]["doc_type"], "")
        self.assertIsNone(chunks[("3", "100")]["pages"])
        self.assertEqual(chunks[("1", "57")]["pages"], (12, 13))

    def test_parse_header_rejects_incomplete_or_forged(self):
        for bad in (
            "[1; chunk_id=5; cosine_distance=0.1]",
            "[1; document_id=5; cosine_distance=0.1]",
            "[1; document_id=x; chunk_id=5; cosine_distance=0.1]",
            "[1; document_id=5; chunk_id=5]",
            "текст [1; document_id=5; chunk_id=5; cosine_distance=0.1]",
        ):
            allowed, _ = formatter.collect_headers(bad)
            self.assertEqual(allowed, set(), bad)

    def test_parse_pages(self):
        for raw, expected in (
            ("12", (12, 12)), ("12,13", (12, 13)), ("3-7", (3, 7)),
            ("7,3", (3, 7)), (" 5 – 6 ", (5, 6)),
            ("", None), (None, None), ("a", None), ("1,2,3", None),
        ):
            self.assertEqual(formatter.parse_pages(raw), expected, raw)

    def test_textbook_pages_to_link(self):
        # metadata.pages is a zero-based PDF index: pdf page = index + 1,
        # printed page = pdf page - 2 (two cover pages).
        url, note = formatter.textbook_pages_link([(12, 13)])
        self.assertTrue(url.endswith("#page=13"))
        self.assertEqual(note, "с. 11–12")
        url, note = formatter.textbook_pages_link([(13, 13)])
        self.assertTrue(url.endswith("#page=14"))
        self.assertEqual(note, "с. 12")
        # Cover pages have no printed number.
        url, note = formatter.textbook_pages_link([(0, 1)])
        self.assertTrue(url.endswith("#page=1"))
        self.assertIsNone(note)
        # The first printed page is clamped to 1.
        self.assertEqual(formatter.textbook_pages_link([(1, 3)])[1], "с. 1–2")

    def test_page_ranges_are_merged_only_when_adjacent(self):
        link = formatter.textbook_pages_link
        # Adjacent / overlapping ranges are merged: 11-12 + 13 + 12-14.
        self.assertEqual(link([(12, 13), (14, 14), (13, 15)])[1], "с. 11–14")
        # Distant chunks of one section are listed separately, not as 109–136.
        self.assertEqual(link([(110, 112), (137, 138)])[1], "с. 109–111, 136–137")
        # The link follows the first cited chunk, the note is sorted.
        url, note = link([(137, 138), (110, 112)])
        self.assertTrue(url.endswith("#page=138"))
        self.assertEqual(note, "с. 109–111, 136–137")
        # At most three ranges are shown.
        many = [(10, 10), (20, 20), (30, 30), (40, 40)]
        self.assertEqual(link(many)[1], "с. 9, 19, 29, …")
        # A cover-page chunk next to a real one is ignored in the note.
        self.assertEqual(link([(0, 1), (12, 12)])[1], "с. 11")

    def test_page_of_known_section_matches_static_table(self):
        # Section 1.1 starts on printed page 12 = PDF page 14 = index 13.
        url, note = formatter.textbook_pages_link([(13, 13)])
        legacy_url, printed = formatter.textbook_link(SECTION_11)
        self.assertEqual(url, legacy_url)
        self.assertEqual(note, f"с. {printed}")

    def test_textbook_sources_with_pages_and_merge(self):
        context = build_context(
            header(1, 1, 57, doc_type="textbook", pages="12,13",
                   document_title=BOOK, section=SECTION_11),
            header(2, 1, 58, doc_type="textbook", pages="14",
                   document_title=BOOK, section=SECTION_11),
            header(3, 1, 90, doc_type="textbook", pages="40,41",
                   document_title=BOOK, section=SECTION_13),
        )
        text, status = self.format(
            "Ответ.\nUSED_SOURCES: 1:57, 1:58, 1:90", context
        )
        self.assertEqual(status, "VALID_SOURCE_IDS")
        url = formatter.TEXTBOOK_URL
        self.assertEqual(
            text,
            "Ответ.\n\n---\n## ✏️ Материалы курса\n"
            f"Ответ составлен на основе учебного пособия: "
            f"[{formatter.TEXTBOOK_CITATION}]({formatter.TEXTBOOK_CARD_URL})\n\n"
            "**Разделы для изучения:**\n"
            f"- [{SECTION_11}]({url}#page=13) — с. 11–13\n"
            f"- [{SECTION_13}]({url}#page=41) — с. 39–40",
        )

    def test_act_sources_have_no_textbook_citation_and_fixed_number(self):
        context = build_context(
            header(1, 202, 210, doc_type="rla", pages="16-18", document_title=ACT_TITLE),
            header(2, 202, 211, doc_type="rla", pages="18-21", document_title=ACT_TITLE),
            header(3, 300, 230, doc_type="rla", pages="9-18", document_title=LAW_TITLE),
        )
        text, status = self.format("Ответ.\nUSED_SOURCES: 202:210, 202:211, 300:230", context)
        self.assertEqual(status, "VALID_SOURCE_IDS")
        self.assertNotIn("учебного пособия", text)
        self.assertIn("## ✏️ Материалы курса\n**Разделы для изучения:**\n", text)
        self.assertIn(
            "- Информационное письмо Банка России от 12.07.2021 № ИН-06-28/49\n", text
        )
        self.assertNotIn("28_49", text)
        self.assertTrue(text.endswith(f"- {LAW_TITLE}"))
        # One line per act even if several chunks are cited.
        self.assertEqual(text.count("ИН-06-28/49"), 1)
        self.assertNotIn("](", text.split("Материалы курса")[1].split("Разделы")[1])

    def test_mixed_sources_keep_citation_order_and_titles(self):
        context = build_context(
            header(1, 202, 210, doc_type="rla", pages="16-18", document_title=ACT_TITLE),
            header(2, 1, 57, doc_type="textbook", pages="12,13",
                   document_title=BOOK, section=SECTION_11),
        )
        text, _ = self.format("Ответ.\nUSED_SOURCES: 1:57, 202:210", context)
        self.assertIn("учебного пособия", text)
        lines = text.split("**Разделы для изучения:**\n")[1].splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith(f"- [{SECTION_11}]("))
        self.assertTrue(lines[1].startswith("- Информационное письмо"))

    def test_legacy_header_still_gets_link_from_static_table(self):
        context = build_context(
            f"[1; document_id=3; chunk_id=100; cosine_distance=0.2149; document_title={SECTION_13}]"
        )
        text, status = self.format("О.\nUSED_SOURCES: 3:100", context)
        self.assertEqual(status, "VALID_SOURCE_IDS")
        self.assertIn(
            f"- [{SECTION_13}]({formatter.TEXTBOOK_URL}#page=42) — с. 40", text
        )

    def test_unknown_title_falls_back_to_document_number(self):
        context = build_context(
            "[1; document_id=7; chunk_id=1; cosine_distance=0.2]",
            header(2, 8, 2, doc_type="textbook", pages="20", document_title=BOOK),
        )
        text, _ = self.format("О.\nUSED_SOURCES: 7:1", context)
        self.assertIn("- Документ №7", text)
        # A textbook chunk without a section is shown under the book title.
        text, _ = self.format("О.\nUSED_SOURCES: 8:2", context)
        self.assertIn(f"- [{BOOK}]({formatter.TEXTBOOK_URL}#page=21) — с. 19", text)

    def test_only_retrieved_pairs_are_accepted(self):
        context = build_context(
            header(1, 1, 57, doc_type="textbook", pages="12", document_title=BOOK,
                   section=SECTION_11),
        )
        text, status = self.format("О.\nUSED_SOURCES: 1:57, 1:999, 5:57, abc", context)
        self.assertEqual(status, "PARTIALLY_VALID_SOURCES")
        self.assertIn("не удалось верифицировать", text)
        self.assertEqual(text.count(SECTION_11), 1)

        text, status = self.format("О.\nUSED_SOURCES: 9:9", context)
        self.assertEqual(status, "NO_VALID_SOURCE_IDS")
        self.assertNotIn("Материалы курса", text)
        self.assertTrue(text.endswith("Не удалось проверить источники этого ответа."))

    def test_markers(self):
        context = build_context(header(1, 1, 57, doc_type="textbook", pages="12"))
        text, status = self.format("Ответ.\nUSED_SOURCES: none", context)
        self.assertEqual((text, status), ("Ответ.", "NO_SOURCES_DECLARED"))
        _, status = self.format("Ответ без отметки", context)
        self.assertEqual(status, "MISSING_OR_MULTIPLE_SOURCE_MARKERS")
        _, status = self.format("USED_SOURCES: 1:57\nUSED_SOURCES: 1:57\nТекст", context)
        self.assertEqual(status, "MISSING_OR_MULTIPLE_SOURCE_MARKERS")
        _, status = self.format("Ответ\nUSED_SOURCES: 1:57\nещё текст", context)
        self.assertEqual(status, "SOURCE_MARKER_NOT_LAST")
        _, status = self.format("Ответ\nUSED_SOURCES:", context)
        self.assertEqual(status, "EMPTY_SOURCE_MARKER")
        with self.assertRaises(ValueError):
            self.format("", context)


class FlowSyncTests(unittest.TestCase):
    """The component code embedded in the flow must equal the .py files."""

    def test_flow_contains_current_component_code(self):
        flow = json.loads(FLOW.read_text(encoding="utf-8"))
        expected = {
            "PostgresCourseSearch": (COMPONENTS / "postgres_course_search.py"),
            "SourcesFormatter": (COMPONENTS / "sources_formatter.py"),
        }
        seen = set()
        for node in flow["data"]["nodes"]:
            kind = node["data"].get("type")
            if kind in expected:
                seen.add(kind)
                code = node["data"]["node"]["template"]["code"]["value"]
                self.assertEqual(
                    code,
                    expected[kind].read_text(encoding="utf-8"),
                    f"{kind} in {FLOW.name} is out of date: run "
                    "python scripts/sync_flow_components.py flows/tutor-flow.json",
                )
        self.assertEqual(seen, set(expected))

    def test_agent_prompt_keeps_source_contract(self):
        # The agent copies "document_id:chunk_id" from the chunk headers.
        flow = json.loads(FLOW.read_text(encoding="utf-8"))
        prompts = [
            node["data"]["node"]["template"].get("system_prompt", {}).get("value", "")
            for node in flow["data"]["nodes"]
        ]
        self.assertTrue(any("USED_SOURCES: document_id:chunk_id" in p for p in prompts))


@unittest.skipUnless(os.getenv("TEST_RAG_DSN"), "TEST_RAG_DSN is not set")
class DatabaseTests(unittest.TestCase):
    """Real SQL against a database restored from the dump (read-only)."""

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict

        cls.psycopg = psycopg
        cls.dsn = os.environ["TEST_RAG_DSN"]
        info = conninfo_to_dict(cls.dsn)
        cls.environment = {
            "TIMEWEB_AI_API_KEY": "key",
            "DB_HOST": str(info.get("host", "localhost")),
            "DB_PORT": str(info.get("port", "5432")),
            "DB_NAME": str(info.get("dbname", "")),
            "DB_USER": str(info.get("user", "")),
            "DB_PASSWORD": str(info.get("password", "") or "x"),
        }

    def search_like(self, embedding, **settings):
        """Run the component with `embedding` as the query embedding."""

        class Client(FakeOpenAI):
            def create(self, model, input):
                data = [types.SimpleNamespace(embedding=embedding)]
                return types.SimpleNamespace(data=data)

        component = search.PostgresCourseSearch(
            query="тест", top_k=settings.get("top_k", 10),
            max_distance=settings.get("max_distance", 2.0),
        )
        with patch.dict(os.environ, self.environment), patch.object(
            search, "OpenAI", Client
        ):
            return component._search()

    def chunk(self, doc_type):
        with self.psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                "SELECT id, embedding::text, metadata FROM document_chunks "
                "WHERE doc_type = %s ORDER BY id LIMIT 1",
                (doc_type,),
            ).fetchone()
        self.assertIsNotNone(row, f"no {doc_type} chunks in the database")
        return row[0], json.loads(row[1]), row[2]

    def test_schema(self):
        with self.psycopg.connect(self.dsn) as conn:
            columns = dict(conn.execute(
                "SELECT column_name, udt_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'document_chunks'"
            ).fetchall())
        self.assertEqual(
            columns,
            {"id": "int8", "doc_type": "doctype", "content": "text",
             "embedding": "vector", "metadata": "jsonb"},
        )

    def test_nearest_chunk_is_the_chunk_itself(self):
        for doc_type in ("textbook", "rla"):
            chunk_id, embedding, metadata = self.chunk(doc_type)
            status, context = self.search_like(embedding)
            self.assertEqual(status, "CONTEXT_FOUND")
            first = context.split("\n\n---\n\n")[0]
            self.assertTrue(first.startswith("[1; "), first[:80])
            self.assertIn(f"chunk_id={chunk_id}; cosine_distance=0.0000", first)
            self.assertIn(f"doc_type={doc_type}", first)
            self.assertIn(f"document_title={search.header_value(metadata['title'])}", first)

            allowed, chunks = formatter.collect_headers(context)
            self.assertGreaterEqual(len(allowed), 1)
            self.assertTrue(any(pair[1] == str(chunk_id) for pair in allowed))

    def test_document_id_is_shared_by_chunks_of_one_document(self):
        chunk_id, embedding, metadata = self.chunk("textbook")
        _, context = self.search_like(embedding)
        with self.psycopg.connect(self.dsn) as conn:
            expected = conn.execute(
                "SELECT min(id) FROM document_chunks WHERE doc_type = 'textbook' "
                "AND metadata ->> 'title' = %s",
                (metadata["title"],),
            ).fetchone()[0]
        allowed, chunks = formatter.collect_headers(context)
        for (document_id, cid), info in chunks.items():
            if info["doc_type"] == "textbook" and info["title"] == search.header_value(
                metadata["title"]
            ):
                self.assertEqual(document_id, str(expected), cid)

    def test_results_are_ordered_and_limited(self):
        _, embedding, _ = self.chunk("textbook")
        status, context = self.search_like(embedding, top_k=3)
        distances = [
            float(line.split("cosine_distance=")[1].split(";")[0].rstrip("]"))
            for line in context.splitlines()
            if line.startswith("[") and "cosine_distance=" in line
        ]
        self.assertEqual(status, "CONTEXT_FOUND")
        self.assertLessEqual(len(distances), 3)
        self.assertEqual(distances, sorted(distances))

    def test_threshold_rejects_orthogonal_query(self):
        # A unit vector is far from every normalised bge-m3 chunk embedding.
        status, context = self.search_like(unit_vector(0), max_distance=0.05)
        self.assertIn(status, ("CONTEXT_INSUFFICIENT",))
        self.assertEqual(context, "")


if __name__ == "__main__":
    unittest.main()
