from glob import glob
from json import load
from pathlib import Path

from parsers import PdfParser
from vectorizers import PdfVectorizer

from sqlalchemy import create_engine, Text, Enum, JSON
from sqlalchemy.engine import URL
from pgvector.sqlalchemy import Vector

DIR = Path(__file__).parent

with open(f"{DIR}/config.json", "r", encoding="utf-8") as f:
    config = load(f)

try:
    engine = create_engine(URL.create(
        f"{config["DBMS"].lower()}+{config["DRIVER"]}",
        username=config["DB_LOGIN"],
        password=config["DB_PASSWORD"],
        host=config["DATABASE_HOST"],
        port=config["DATABASE_PORT"],
        database=config["DB_NAME"]
    ))
except Exception as e:
    raise Exception(f"Ошибка при подключении к БД: {e}")

try:
    textbook_parser = PdfParser(f"{DIR}/Устойчивое развитие. Системный подход.pdf")
    textbook_parser.set_pipeline_options()
    textbook_parser.set_converter_format()
except Exception as e:
    raise Exception(f"Ошибка при инициализации PDF-парсера: {e}")
try:
    textbook_parser.quick_run(md=True)
except Exception as e:
    raise Exception(f"Ошибка при запуске PDF-парсера: {e}")

try:
    textbook_vectorizer = PdfVectorizer(
        initial_state=[["section", "О курсе"], ["paragraph", None]],
        build_hierarchy=lambda st: {"section": st[0][1], "paragraph": st[1][1]},
        ignored_values=["Рецензенты:"],
        path=f"{DIR}/Устойчивое развитие. Системный подход.json"
    )
except Exception as e:
    raise Exception(f"Ошибка при иницализации PDF-векторайзера: {e}")

try:
    textbook_chunks = textbook_vectorizer.get_chunks(
        source="library", doc_type="textbook", 
        title="Устойчивое развитие: системный подход", 
        authors=[
            "Орешкина Т. А.", "Соболев А. Б.", 
            "Селезнев А. А.", "Бакланова Е. Ю.", 
            "Прокофьев И. Л.", "Москвина Е. А.", 
            "Тополя И. В."
        ]
    )
except Exception as e:
    raise Exception(f"Ошибка при разбиении PDF: {e}")
    

try:
    vectors = textbook_vectorizer.add_vectors(textbook_chunks)
    vectors.to_sql(
        name=config["VEC_TABLE"],
        con=engine,
        if_exists="append",
        index=False,
        dtype={
            "doc_type": Enum(),
            "content": Text(),
            "embedding": Vector(1024),
            "metadata": JSON()
        }
    )
except Exception as e:
    raise Exception(f"Ошибка при пополнении таблицы векторов: {e}")

paths = glob("*.json", root_dir=f"{DIR}/acts")
try:
    act_vectorizer = PdfVectorizer(
        initial_state=[["act_title", None], ["chapter", None], ["section", None], ["article", None], ["part", None]],
        build_hierarchy=lambda st: {"act_title": st[0][1], "chapter": st[1][1], "section": st[2][1], "article": st[3][1], "part": st[4][1]},
        chunk_size=10000, chunk_ovelap=0
    )
except Exception as e:
    raise Exception(f"Ошибка при инициализации PDF-векторайзера: {e}")

for path in paths:
    title = Path(path).stem
    try:
        act_vectorizer.set_path(f"{DIR}/acts/{path}")
    except Exception as e:
        raise Exception(f"Ошибка при изменении пути векторайзера")

    try:
        act_chunks = act_vectorizer.get_chunks(
            source="legal_acts", doc_type="rla",
            title=title, authors=None
        )
    except Exception as e:
        raise Exception(f"Ошибка при чанкинге PDF: {e}")

    try: 
        vectors = act_vectorizer.add_vectors(act_chunks)
        vectors.to_sql(
            name=config["VEC_TABLE"],
            con=engine,
            if_exists="append",
            index=False,
            dtype={
                "doc_type": Enum(),
                "content": Text(),
                "embedding": Vector(1024),
                "metadata": JSON()
            }
        )
    except Exception as e:
        raise Exception(f"Ошибка при пополнении БД: {e}")
