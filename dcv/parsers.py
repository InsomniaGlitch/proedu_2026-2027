from pathlib import Path
from glob import glob

from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import OcrOptions, EasyOcrOptions, PdfPipelineOptions, TableFormerMode
from docling.datamodel.document import ConversionResult
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc.document import DoclingDocument

class PdfParser:
    "PDF-парсер на базе Docling. Для быстрой настройки под GPU есть сеттеры. При необходимости расширенной настройки редактируются атрибуты класса"
    
    pipeline_options = PdfPipelineOptions()
    converter = DocumentConverter()
    
    def __init__(self, dirpath: str = None) -> None:
        if not isinstance(self.pipeline_options, PdfPipelineOptions):
            raise TypeError(f"pipeline_options должны быть типа PdfPipelineOptions, не {type(self.pipeline_options)}")
        if not isinstance(self.converter, DocumentConverter):
            raise TypeError(f"converter должен быть типа DocumentConverter, не {type(self.converter)}")
        
        self.paths: list[str] = glob("*.pdf", root_dir=dirpath)

    def set_pipeline_options(self, num_threads: int = 8, device: str = AcceleratorDevice.CUDA, 
                             do_table_structure: bool = True, table_structure_mode: str = TableFormerMode.ACCURATE, table_cell_matching: bool = True,
                             do_ocr: bool = False, ocr_options: OcrOptions = EasyOcrOptions(lang=['ru', 'en']),
                             layout_batch_size : int = 16, table_batch_size: int = 8) -> None:
        "Позволяет настроить некоторые параметры PDF-пайплайна"
        # hardware ускорение
        self.pipeline_options.accelerator_options = AcceleratorOptions(num_threads, device)

        # таблицы
        self.pipeline_options.do_table_structure = do_table_structure
        self.pipeline_options.table_structure_options.mode = table_structure_mode
        self.pipeline_options.table_structure_options.do_cell_matching = table_cell_matching

        # optical character recognition - картинки
        self.pipeline_options.do_ocr = do_ocr
        self.pipeline_options.ocr_options = ocr_options

        # батчинг
        self.pipeline_options.layout_batch_size = layout_batch_size
        self.pipeline_options.table_batch_size = table_batch_size

    def set_converter_format(self, format: dict = None) -> None:
        "Задаёт формат конвертера"
        if format is None:
            format = {InputFormat.PDF: PdfFormatOption(pipeline_options=self.pipeline_options)}
        self.converter.format_to_options = format

    def get_pipeline_options(self) -> PdfPipelineOptions:
        "Возвращает PdfPipelineOptions"
        return self.pipeline_options

    def get_converter(self) -> DocumentConverter:
        "Возвращает DocumentConverter"
        return self.converter

    def get_path(self) -> str:
        "Возвращает путь к файлу"
        return self.paths

    def _convert(self, path) -> ConversionResult:
        "Возвращает предварительно конвертированный файл в виде ConversionResult"
        return self.converter.convert(path)

    def _save_json(self, conversion: ConversionResult, savedir: str = None, filename: str = None, md: bool = False) -> None:
        "Сохраняет предварительно конвертированный файл в виде json"
        path = Path(self.paths[0])
        if savedir is None:
            savedir = path.parent
        
        doc: DoclingDocument = conversion.document
        if filename is None:
            filename = path.stem

        if md:
            with open(f'{savedir}/{filename}.md', 'w', encoding='utf-8') as f:
                f.write(doc.export_to_markdown())
        doc.save_as_json(f'{savedir}/{filename}.json', ensure_ascii=False)

    def quick_run(self, savedir: str = None, filename: str = None, md: bool = False) -> None:
        "Автоматически конвертирует и сохраняет файл в формате json"
        for path in self.paths:
            result: ConversionResult = self._convert(path)
            self._save_json(result, savedir, filename, md)