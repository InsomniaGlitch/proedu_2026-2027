from typing import Any, Callable
from copy import deepcopy

import pandas as pd
from numpy import dtype, ndarray
from docling_core.types.doc import DoclingDocument, SectionHeaderItem, TextItem
from sentence_transformers import SentenceTransformer

class PdfVectorizer:
    "PDF-векторайзер на базе Sentence Transformer (BAAI/bge-m3)"
    def __init__(
            self, 
            initial_state: list[list[str, Any]], build_hierarchy: Callable[[dict[str, Any]], dict[str, Any]], 
            path: str = None, chunk_size: int = 2000, chunk_ovelap: int = 200, ignored_values: list[str] = []
    ) -> None:
        self.state: list[list[str]] = deepcopy(initial_state)
        self.build_hierarchy: Callable[[dict[str, Any]], dict[str, Any]] = build_hierarchy
        self.ignored: list[str] = ignored_values
        self.path: str = path
        self.doc: DoclingDocument | None = DoclingDocument.load_from_json(path) if path is not None else None
        self.chunk_size: int = chunk_size
        self.chunk_overlap: int = chunk_ovelap

    def set_path(self, path: str) -> None:
        "Задаёт новый путь к векторизируемому документу и соответствующий DoclingDocument"
        self.path = path
        self.doc = DoclingDocument.load_from_json(path)

    def _prep_chunks(self, df: pd.DataFrame) -> pd.DataFrame:
        "Подготавливает текст чанков к векторизированию"
        df['content'] = df['content'].str.replace('\n', ' ')
        df['content'] = df['content'].str.replace(r'\s+', ' ', regex=True)
        df = df[df['content'].str.strip() != '']
        df = df[df['content'].str.len() > 10]
        df = df.drop_duplicates(subset=['content'], keep='first')
        return df

    def add_vectors(self, df: pd.DataFrame) -> pd.DataFrame:
        "Векторизирует текст чанков"
        if df.empty:
            return df
        model = SentenceTransformer('BAAI/bge-m3', device='cuda', local_files_only=True)
        
        df_prep: pd.DataFrame = self._prep_chunks(df.copy())
        texts: list[str] = df_prep['content'].fillna('').astype(str).to_list()

        vectors: ndarray[tuple[Any, ...], dtype[Any]] = model.encode(
            texts,
            batch_size=64,
            show_progress_bar=True
        )
        
        df['embedding'] = list(vectors)
        df = df[~df['embedding'].map(tuple).duplicated(keep='first')]

        return df

    def get_chunks(self, source: str, doc_type: str, title: str, authors: list[str] | None = None) -> pd.DataFrame:
        "Разбивает документ на чанки"
        chars = 0
        chunks = []
        overlap = []
        txts = []
        pages = []

        for item, _ in self.doc.iterate_items():
            if isinstance(item, SectionHeaderItem):
                for i in range(len(self.state)):
                    if item.level == i + 1:
                        self.state[i][1] = None if item.text in self.ignored else item.text
                continue

            page_no: int | None = item.prov[0].page_no - 1 if item.prov else None

            if isinstance(item, TextItem) and (txt := item.text.strip()):
                txts.append(txt)
                pages.append(page_no)
                chars += len(txt)

                if chars >= self.chunk_size - self.chunk_overlap:
                    distinct_pages = set(pages)
                    if not pages:
                        page_numbers = None
                    elif len(distinct_pages) == 1:
                        page_numbers = str(pages[0])
                    elif len(distinct_pages) == 2:
                        page_numbers: str = ",".join(map(str, (min(distinct_pages), max(distinct_pages))))
                    else:
                        page_numbers: str = f"{min(pages)}-{max(pages)}"

                    row = {
                        "source": source,
                        "title": title,
                        "authors": authors,
                        "pages": page_numbers,
                        "hierarchy": self.build_hierarchy(self.state)
                    }

                    chunk = {
                        "doc_type": doc_type,
                        "content": " ".join(overlap + txts),
                        "embedding": None,
                        "metadata": row
                    }

                    if self.chunk_overlap > 0:
                        overlap: list[str] = [f"...{txt[:-self.chunk_overlap]}"]

                    txts.clear()
                    pages.clear()
                    chars = 0

                    chunks.append(chunk)

        return pd.DataFrame(chunks)