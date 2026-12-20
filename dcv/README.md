# DCV

Скрипты для подготовки документов к поиску по векторной базе данных:

- конвертируют PDF учебника в Markdown и JSON
- разбивают учебник и документы из `acts/` на текстовые фрагменты
- создают эмбеддинги с помощью `BAAI/bge-m3`
- сохраняют фрагменты в таблицу PostgreSQL с расширением `pgvector`

## Требования

- Python 3.10+
- NVIDIA GPU с CUDA для векторизации

Для загрузки модели в локальный кэш Hugging Face выполните один раз:

```powershell
python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-m3')"
```

## Установка

Из корня репозитория выполните:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Настройка

В файле `dcv/config.json` задайте параметры подключения и имя таблицы:

```json
{
  "DBMS": "PostgreSQL",
  "DRIVER": "psycopg",
  "DATABASE_HOST": "localhost",
  "DATABASE_PORT": 5432,
  "DB_LOGIN": "postgres",
  "DB_PASSWORD": "пароль",
  "DB_NAME": "имя_базы",
  "VEC_TABLE": "таблица_чанков"
}
```

## Запуск

Из папки репозитория выполните:

```powershell
python dcv/main.py
```

Скрипт:

1. читает настройку БД из `config.json`;
2. конвертирует PDF учебника и сохраняет Markdown/JSON рядом с PDF;
3. разбивает учебник и файлы из `acts/` на чанки;
4. создаёт 1024-мерные эмбеддинги;
5. добавляет записи в таблицу `VEC_TABLE` с параметром `if_exists="append"`.

Повторный запуск может добавить в таблицу повторяющиеся записи. Перед повторным запуском очистите или обновите целевую таблицу, если уникальность записей в ней не обеспечена автоматически.
