import asyncio
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import tempfile
import uuid
from pathlib import Path
from zipfile import BadZipFile

import httpx
import psycopg2
from psycopg2 import errors
from PyPDF2 import PdfReader
from PyPDF2.errors import PdfReadError
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

if __package__:
    from .course_guard import CourseGuard
else:
    from course_guard import CourseGuard

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:5500",
        "http://127.0.0.1:5500",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount(
    "/static",
    StaticFiles(directory=str(BASE_DIR / "static")),
    name="static",
)
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str


class ChatRequest(BaseModel):
    message: str
    # Чат, в который пишем (если не указан — последний активный чат).
    chat_id: int | None = None
    # id сообщения пользователя, которое переписываем: оно и всё после него удаляются.
    replace_from: int | None = None


class ChatRenameRequest(BaseModel):
    title: str


class ReviewRequest(BaseModel):
    decision: str
    comment: str = ""


def extract_langflow_response(payload: dict) -> str:
    for flow_output in payload.get("outputs", []):
        if not isinstance(flow_output, dict):
            continue
        for component_output in flow_output.get("outputs", []):
            if not isinstance(component_output, dict):
                continue

            results = component_output.get("results")
            if isinstance(results, dict):
                message = results.get("message")
                if isinstance(message, dict) and message.get("text"):
                    return str(message["text"])
                if isinstance(message, str) and message.strip():
                    return message

            for item in component_output.get("messages", []):
                if not isinstance(item, dict):
                    continue
                message = item.get("message")
                if isinstance(message, dict) and message.get("text"):
                    return str(message["text"])
                if isinstance(message, str) and message.strip():
                    return message

            artifacts = component_output.get("artifacts")
            if isinstance(artifacts, dict):
                message = artifacts.get("message")
                if isinstance(message, str) and message.strip():
                    return message

    for key in ("text", "response", "output", "message"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value

    raise ValueError("Langflow response did not contain a chat message")


async def get_ai_response(text: str, user_id: int, session_id: str) -> str:
    return await CourseGuard().check(
        text, lambda question: run_tutor(question, user_id, session_id)
    )


async def run_tutor(text: str, user_id: int, session_id: str) -> str:
    base_url = os.getenv("LANGFLOW_BASE_URL", "http://localhost:7860").rstrip("/")
    flow_id = os.getenv("LANGFLOW_FLOW_ID", "").strip()
    api_key = os.getenv("LANGFLOW_API_KEY", "").strip()
    try:
        timeout = float(os.getenv("LANGFLOW_TIMEOUT_SECONDS", "30"))
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Некорректный таймаут Langflow") from exc

    if not flow_id or not api_key or timeout <= 0:
        raise HTTPException(
            status_code=503,
            detail="Интеграция Langflow не настроена",
        )

    payload = {
        "input_type": "chat",
        "input_value": text,
        "output_type": "chat",
        "session_id": session_id,
    }
    if os.getenv("LANGFLOW_TUTOR_PAYLOAD", "flat") == "nested":
        payload = {"input_request": {**payload, "user_id": str(user_id)}}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{base_url}/api/v1/run/{flow_id}",
                params={"stream": "false"},
                headers={
                    "x-api-key": api_key,
                },
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            # This output in flows/tutor-flow.json contains raw PostgreSQL search hits.
            for flow in data.get("outputs", []):
                if isinstance(flow, dict) and isinstance(flow.get("outputs"), list):
                    flow["outputs"] = [
                        item for item in flow["outputs"]
                        if isinstance(item, dict) and item.get("component_id") != "ChatOutput-GS5pG"
                    ]
            return extract_langflow_response(data)
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=503, detail="Время ожидания Langflow истекло") from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Langflow вернул ошибку") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail="Не удалось связаться с Langflow") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=502, detail="Некорректный ответ Langflow") from exc


async def get_reviewer_response(text: str, user_id: int) -> dict:
    base_url = os.getenv("LANGFLOW_BASE_URL", "http://localhost:7860").rstrip("/")
    flow_id = os.getenv("LANGFLOW_REVIEWER_FLOW_ID", "").strip()
    api_key = os.getenv("LANGFLOW_API_KEY", "").strip()
    try:
        timeout = float(os.getenv("LANGFLOW_TIMEOUT_SECONDS", "30"))
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Некорректный таймаут Langflow") from exc

    if not flow_id or not api_key or timeout <= 0:
        raise HTTPException(status_code=503, detail="Reviewer Langflow не настроен")

    run_id = str(uuid.uuid4())
    payload = {
        "action": "submit_and_review",
        "telegram_id": user_id,
        "run_id": run_id,
        "text": text,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{base_url}/api/v1/run/{flow_id}",
                params={"stream": "false"},
                headers={"x-api-key": api_key},
                json={
                    "input_value": json.dumps(payload, ensure_ascii=False),
                    "input_type": "chat",
                    "output_type": "chat",
                    "session_id": run_id,
                },
            )
            response.raise_for_status()
            response_text = extract_langflow_response(response.json())
            result = json.loads(response_text)
            if not isinstance(result, dict):
                raise ValueError("Reviewer response is not an object")
            return result
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=503, detail="Время ожидания Reviewer истекло") from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Reviewer Langflow вернул ошибку") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail="Не удалось связаться с Reviewer Langflow") from exc
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=502, detail="Некорректный ответ Reviewer Langflow") from exc


def extract_reviewer_results(payload: dict) -> dict:
    for flow_output in payload.get("outputs", []):
        if not isinstance(flow_output, dict):
            continue
        for component_output in flow_output.get("outputs", []):
            if not isinstance(component_output, dict):
                continue

            results = component_output.get("results")
            if isinstance(results, dict):
                return results

    raise ValueError("Reviewer Langflow response did not contain results")


sessions = {}


def get_db_connection():
    settings = {
        "DB_HOST": os.getenv("DB_HOST"),
        "DB_PORT": os.getenv("DB_PORT"),
        "DB_NAME": os.getenv("DB_NAME"),
        "DB_USER": os.getenv("DB_USER"),
        "DB_PASSWORD": os.getenv("DB_PASSWORD"),
    }
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise psycopg2.OperationalError(
            "Missing required database settings: " + ", ".join(missing)
        )

    return psycopg2.connect(
        host=settings["DB_HOST"],
        port=settings["DB_PORT"],
        dbname=settings["DB_NAME"],
        user=settings["DB_USER"],
        password=settings["DB_PASSWORD"],
    )


def authenticate_user(username: str, password: str):
    password_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, password_hash, role FROM users WHERE username = %s",
                (username,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        user_id, stored_hash, role = row
        if stored_hash is None or not secrets.compare_digest(str(stored_hash), password_hash):
            return None
        return {"id": user_id, "role": role}
    finally:
        conn.close()


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return RedirectResponse(url="/login", status_code=302)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html")


@app.post("/api/login")
def login(payload: LoginRequest):
    try:
        user = authenticate_user(payload.username, payload.password)
    except psycopg2.OperationalError:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось подключиться к PostgreSQL"},
        )
    if user is None:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Неверный логин или пароль"},
        )

    token = str(uuid.uuid4())
    sessions[token] = {
        "user_id": user["id"],
        "username": payload.username,
        "role": user["role"],
    }
    response = JSONResponse(content={"status": "ok", "role": user["role"]})
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html")


@app.post("/api/register")
def register(payload: RegisterRequest):
    username = payload.username.strip()
    if len(username) < 3:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Логин должен содержать минимум 3 символа"},
        )
    if len(payload.password) < 6:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Пароль должен содержать минимум 6 символов"},
        )

    password_hash = hashlib.sha256(payload.password.encode("utf-8")).hexdigest()
    try:
        conn = get_db_connection()
    except psycopg2.OperationalError:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "message": "Регистрация сейчас недоступна: не удалось подключиться к PostgreSQL.",
            },
        )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (username, password_hash, role)
                VALUES (%s, %s, 'student')
                RETURNING id
                """,
                (username, password_hash),
            )
            user_id = cur.fetchone()[0]
        conn.commit()
    except errors.UniqueViolation:
        conn.rollback()
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "Пользователь с таким логином уже существует"},
        )
    finally:
        conn.close()

    token = str(uuid.uuid4())
    sessions[token] = {"user_id": user_id, "username": username, "role": "student"}
    response = JSONResponse(
        content={"status": "ok", "role": "student", "redirect": "/dashboard"}
    )
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/dashboard-placeholder", response_class=HTMLResponse)
def dashboard_placeholder(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    username = html.escape(session["username"])
    return HTMLResponse(
        f"""
        <!DOCTYPE html>
        <html lang="ru">
        <head>
          <meta charset="UTF-8">
          <meta name="viewport" content="width=device-width, initial-scale=1.0">
          <title>Личный кабинет</title>
          <link rel="stylesheet" href="/static/style.css">
        </head>
        <body>
          <main class="login-page">
            <section class="card">
              <h1>Добро пожаловать, {username}!</h1>
              <p class="subtitle">Раздел личного кабинета временно находится в разработке.</p>
              <a class="btn btn-primary" href="/login" onclick="event.preventDefault(); fetch('/api/logout').then(() => location.href='/login')">Выйти</a>
            </section>
          </main>
        </body>
        </html>
        """
    )


def get_session(request: Request):
    token = request.cookies.get("session_token")
    return sessions.get(token) if token else None


def parse_submission_file(file_value: str):
    try:
        submission_file = json.loads(file_value)
    except (TypeError, json.JSONDecodeError):
        return {"filename": str(file_value), "content": ""}

    if not isinstance(submission_file, dict):
        return {"filename": str(file_value), "content": ""}

    filename = submission_file.get("filename")
    content = submission_file.get("content")
    if not isinstance(filename, str) or not isinstance(content, str):
        return {"filename": str(file_value), "content": ""}
    return {"filename": filename, "content": content}

REVIEW_BLOCK_TITLES = {
    "problem_goal_constraints": "Проблема, цель и ограничения",
    "data": "Исходные данные",
    "systems_approach": "Системный подход",
    "justification_feasibility": "Обоснованность и реалистичность",
    "structure_logic": "Структура и логика",
    "indicators_risks": "Показатели, риски и реализация",
}


REVIEW_VERDICT_CLASSES = {"есть": "ok", "частично": "revision", "нет": "no"}
COURSE_REVIEW_BLOCK_TITLES = {
    "ideas": "Основная идея",
    "content": "Содержание",
    "standards": "Точность выбора комбинации стандартов",
    "justification": "Обоснование выбора",
    "tools": "Инструменты отчётности",
    "priorities": "Приоритетные разделы отчётности (E, S, G)",
    "assurance": "Рекомендации по внешнему заверению",
}

def parse_reviewer_checklist(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []

    if not isinstance(value, dict):
        return []
    result = value.get("result")
    if not isinstance(result, dict):
        return []

    checklist = result.get("checklist_results")
    if not isinstance(checklist, list):
        return []

    version = result.get("rubric_version")
    scored = isinstance(version, str) and version.startswith("openedu-ora-score-v1:")
    titles = {**REVIEW_BLOCK_TITLES, **COURSE_REVIEW_BLOCK_TITLES}

    parsed = []
    for item in checklist:
        if not isinstance(item, dict):
            continue
        block_id = item.get("block_id")
        verdict = item.get("verdict")
        if block_id not in titles or verdict not in REVIEW_VERDICT_CLASSES:
            continue
        points, max_points = item.get("points"), item.get("max_points")
        if (not scored or type(points) is not int or type(max_points) is not int or not 0 <= points <= max_points or max_points == 0):
            points = max_points = None
        parsed.append(
            {
                "block_id": block_id,
                "title": titles[block_id],
                "points": points,
                "max_points": max_points,
                "rubric_version": version,
                "verdict": verdict,
                "verdict_class": REVIEW_VERDICT_CLASSES[verdict],
                "needs_attention": verdict != "есть",
                "evidence": _clean_text(item.get("evidence")),
                "remark": _clean_text(item.get("remark")),
                "recommendation": _clean_text(item.get("recommendation")),
            }
        )
    return parsed


def _clean_text(value) -> str:
    """Return a stripped string; anything that is not a string becomes ''."""
    return value.strip() if isinstance(value, str) else ""


REVIEW_INTRO_DEFAULT = (
    "Предварительная проверка Reviewer. Решение принимает преподаватель."
)


def summarize_review(checklist: list, feedback_text=None) -> dict:
    """Build the numbers shown in the summary card of the review page.

    ``checklist`` is the output of ``parse_reviewer_checklist``. A block counts
    as 1 point for «есть», 0.5 for «частично» and 0 for «нет».
    """
    total = len(checklist)
    counts = {"ok": 0, "revision": 0, "no": 0}
    for item in checklist:
        counts[item["verdict_class"]] += 1

    attention = [item for item in checklist if item["needs_attention"]]
    scored = bool(checklist) and all(item.get("points") is not None for item in checklist)
    points = sum(item["points"] for item in checklist) if scored else None
    max_points = sum(item["max_points"] for item in checklist) if scored else None
    coverage = counts["ok"] + counts["revision"] * 0.5
    percent = round(points / max_points * 100) if scored else round(coverage / total * 100) if total else 0
    score_note = ""
    if scored:
        assignment = checklist[0]["rubric_version"].rsplit(":", 1)[-1]
        if assignment.startswith("4.1-"):
            score_note = "Баллы по тексту ответа. Исходная схема не передана Reviewer."
        elif assignment == "4.3":
            score_note = "Баллы по условию и рубрике курса. Экспертное решение не передано Reviewer."

    if not total:
        level = "none"
    elif not attention:
        level = "ok"
    elif counts["no"] * 2 >= total:
        level = "no"
    else:
        level = "revision"

    headlines = {
        "none": "Данных проверки нет",
        "ok": "Все блоки раскрыты",
        "revision": "Есть что доработать",
        "no": "Много недостающих блоков",
    }

    intro = REVIEW_INTRO_DEFAULT
    if isinstance(feedback_text, str):
        first_paragraph = feedback_text.strip().split("\n\n", 1)[0].strip()
        starts_with_block = any(
            first_paragraph.startswith(f"{title}:")
            for title in REVIEW_BLOCK_TITLES.values()
        )
        if first_paragraph and not starts_with_block:
            intro = first_paragraph

    return {
        "total": total,
        "counts": counts,
        "percent": percent,
        "points": points,
        "max_points": max_points,
        "score_note": score_note,
        "level": level,
        "headline": headlines[level],
        "ok_text": f"{counts['ok']} из {total} блоков раскрыты полностью" if total else "",
        "attention_count": len(attention),
        "attention": [
            {"index": index, "title": item["title"], "verdict_class": item["verdict_class"]}
            for index, item in enumerate(checklist, start=1)
            if item["needs_attention"]
        ],
        "intro": intro,
    }


_FEEDBACK_HEADER_RE = re.compile(
    r"(?m)^(" + "|".join(re.escape(t) for t in REVIEW_BLOCK_TITLES.values()) + r"):\s*"
    r"(есть|частично|нет)\s*$"
)
_FEEDBACK_RECOMMENDATION_RE = re.compile(r"(?m)^Рекомендация:\s*")
_INLINE_FEEDBACK_HEADER_RE = re.compile(r"(?m)^(.+?):\s*(есть|частично|нет)\.\s*")
_INLINE_FEEDBACK_RECOMMENDATION_RE = re.compile(r"(?m)(?:^|\s)Рекомендация:\s*")
_TEACHER_FEEDBACK_RE = re.compile(
    r"^Решение:\s*(?P<decision>[^\n]+)"
    r"(?:\n\s*\nКомментарий преподавателя:\s*\n(?P<comment>.*))?$",
    re.DOTALL,
)


def parse_feedback_text(text) -> dict | None:
    """Turn the raw text of ``feedbacks.text`` into a structure for templates.

    Three kinds of feedback are stored in the same column:

    * ``reviewer`` – the long text produced by the Reviewer flow;
    * ``teacher`` – «Решение: …» with an optional teacher comment;
    * ``plain`` – anything else (shown as is, line breaks preserved).
    """
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.replace("\r\n", "\n").strip()

    headers = list(_FEEDBACK_HEADER_RE.finditer(text))
    if headers:
        sections = []
        for position, header in enumerate(headers):
            end = headers[position + 1].start() if position + 1 < len(headers) else len(text)
            body = text[header.end():end].strip()
            split = _FEEDBACK_RECOMMENDATION_RE.search(body)
            if split:
                remark = body[: split.start()].strip()
                recommendation = body[split.end():].strip()
            else:
                remark, recommendation = body, ""
            verdict = header.group(2)
            sections.append(
                {
                    "title": header.group(1),
                    "verdict": verdict,
                    "verdict_class": REVIEW_VERDICT_CLASSES[verdict],
                    "needs_attention": verdict != "есть",
                    "remark": remark,
                    "recommendation": recommendation,
                }
            )
        counts = {"ok": 0, "revision": 0, "no": 0}
        for section in sections:
            counts[section["verdict_class"]] += 1
        return {
            "kind": "reviewer",
            "intro": text[: headers[0].start()].strip(),
            "sections": sections,
            "counts": counts,
            "total": len(sections),
        }

    inline_headers = list(_INLINE_FEEDBACK_HEADER_RE.finditer(text))
    if inline_headers:
        sections = []
        counts = {"ok": 0, "revision": 0, "no": 0}
        for position, header in enumerate(inline_headers):
            end = inline_headers[position + 1].start() if position + 1 < len(inline_headers) else len(text)
            body = text[header.end():end].strip()
            split = _INLINE_FEEDBACK_RECOMMENDATION_RE.search(body)
            if split:
                remark = body[:split.start()].strip()
                recommendation = body[split.end():].strip()
            else:
                remark, recommendation = body, ""
            verdict = header.group(2)
            verdict_class = REVIEW_VERDICT_CLASSES[verdict]
            counts[verdict_class] += 1
            sections.append(
                {
                    "title": header.group(1).strip(),
                    "verdict": verdict,
                    "verdict_class": verdict_class,
                    "needs_attention": verdict != "есть",
                    "remark": remark,
                    "recommendation": recommendation,
                }
            )
        return {
            "kind": "reviewer",
            "intro": text[:inline_headers[0].start()].strip(),
            "sections": sections,
            "counts": counts,
            "total": len(sections),
        }

    teacher = _TEACHER_FEEDBACK_RE.match(text)
    if teacher:
        decision = teacher.group("decision").strip()
        return {
            "kind": "teacher",
            "decision": decision,
            "decision_class": {"Допустить": "ok", "На доработку": "revision"}.get(decision, "none"),
            "comment": (teacher.group("comment") or "").strip(),
        }

    return {"kind": "plain", "text": text}


@app.get("/dashboard", response_class=HTMLResponse)
def student_dashboard(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "student":
        return RedirectResponse(url="/teacher/dashboard", status_code=302)
    return templates.TemplateResponse(
        request, "student_dashboard.html", {"username": session["username"]}
    )

def student_feedback_view(submission):
    previous = parse_feedback_text(submission["feedback"])
    checklist = parse_reviewer_checklist(submission["review_result"])
    if not checklist:
        return previous
    return {
        "kind": "reviewer",
        "sections": checklist,
        "teacher": previous if previous and previous["kind"] == "teacher" else None,
        **summarize_review(checklist, submission["review_feedback"]),
    }

@app.get("/submissions", response_class=HTMLResponse)
def submissions_page(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "student":
        return RedirectResponse(url="/teacher/dashboard", status_code=302)
    return templates.TemplateResponse(
        request,
        "submissions.html",
        {
            "username": session["username"],
            "submissions": [
                {**submission, "feedback_view": student_feedback_view(submission)}
                for submission in get_student_submissions(session["user_id"])
            ],
        },
    )


def get_student_submissions(user_id: int):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, u.username, s.file, s.status, s.created_at,
                       feedback.text, ai.checklist_results, ai.text
                FROM submissions AS s
                JOIN users AS u ON u.id = s.student_id
                LEFT JOIN LATERAL (
                    SELECT r.checklist_results, f.text
                    FROM review_runs AS rr
                    JOIN reviews AS r ON r.run_uuid = rr.uuid
                    JOIN feedbacks AS f ON f.id = r.feedback_id
                    WHERE rr.submission_id = s.id AND rr.run_status = 'completed'
                    ORDER BY r.id DESC
                    LIMIT 1
                ) AS ai ON TRUE
                LEFT JOIN LATERAL (
                    SELECT f.text
                    FROM review_runs AS rr
                    JOIN reviews AS r ON r.run_uuid = rr.uuid
                    JOIN feedbacks AS f ON f.id = r.feedback_id
                    WHERE rr.submission_id = s.id
                    ORDER BY r.id DESC
                    LIMIT 1
                ) AS feedback ON TRUE
                WHERE u.id = %s
                ORDER BY s.created_at DESC
                """,
                (user_id,),
            )
            rows = cur.fetchall()
        return [
            {
                "id": submission_id,
                "username": username,
                "filename": parse_submission_file(file_value)["filename"],
                "status": status,
                "date": created_at.strftime("%d.%m.%Y %H:%M"),
                "feedback": feedback_text if feedback_text is not None else review_feedback,
                "review_result": review_result,
                "review_feedback": review_feedback,
            }
            for (submission_id, username, file_value, status, created_at, feedback_text,
                 review_result, review_feedback) in rows
        ]
    finally:
        conn.close()

@app.get("/api/submissions")
def list_submissions(request: Request):
    session = get_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Войдите, чтобы просмотреть работы"},
        )
    if session["role"] != "student":
        return JSONResponse(
            status_code=403,
            content={"status": "error", "message": "Работы доступны только студентам"},
        )
    return JSONResponse(
        content={
            "status": "ok",
            "submissions": get_student_submissions(session["user_id"]),
        }
    )


@app.post("/api/submissions")
async def create_submission(request: Request, file: UploadFile = File(...)):
    session = get_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Войдите, чтобы загрузить работу"},
        )
    if session["role"] != "student":
        return JSONResponse(
            status_code=403,
            content={"status": "error", "message": "Загружать работы могут только студенты"},
        )

    filename = Path(file.filename or "").name
    extension = Path(filename).suffix.lower()
    if extension not in {".pdf", ".docx"}:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Поддерживаются только файлы PDF и DOCX"},
        )

    with tempfile.TemporaryDirectory(prefix="student-submission-") as temp_dir:
        uploaded_file = Path(temp_dir) / f"submission{extension}"
        with uploaded_file.open("wb") as destination:
            shutil.copyfileobj(file.file, destination)

        if uploaded_file.stat().st_size == 0:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "Файл пуст"},
            )

        try:
            if extension == ".pdf":
                extracted_text = "\n".join(
                    page.extract_text() or "" for page in PdfReader(uploaded_file).pages
                )
            else:
                document = Document(uploaded_file)
                document_text = [paragraph.text for paragraph in document.paragraphs]
                document_text.extend(
                    cell.text
                    for table in document.tables
                    for row in table.rows
                    for cell in row.cells
                )
                extracted_text = "\n".join(document_text)
            stored_file = json.dumps(
                {
                    "filename": filename,
                    "content": extracted_text.replace("\x00", ""),
                },
                ensure_ascii=False,
            )
        except (PdfReadError, ValueError, OSError, EOFError, PackageNotFoundError, BadZipFile):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "Не удалось прочитать файл"},
            )

    try:
        conn = get_db_connection()
    except psycopg2.OperationalError:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось подключиться к PostgreSQL"},
        )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (student_id, file, status, created_at)
                VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                """,
                (session["user_id"], stored_file, "На проверке"),
            )
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(content={"status": "ok"})


@app.get("/teacher/dashboard", response_class=HTMLResponse)
def teacher_dashboard(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "teacher":
        return RedirectResponse(url="/dashboard", status_code=302)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status IN ('На проверке', 'on_check')),
                    COUNT(*) FILTER (WHERE status = 'На доработке'),
                    COUNT(*) FILTER (WHERE status = 'Проверено')
                FROM submissions
                """
            )
            on_review, need_revision, reviewed = cur.fetchone()
    finally:
        conn.close()

    return templates.TemplateResponse(
        request,
        "teacher_dashboard.html",
        {
            "username": session["username"],
            "on_review": on_review,
            "need_revision": need_revision,
            "reviewed": reviewed,
        },
    )


def feature_placeholder(request: Request, role: str, title: str):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != role:
        dashboard_url = "/teacher/dashboard" if session["role"] == "teacher" else "/dashboard"
        return RedirectResponse(url=dashboard_url, status_code=302)

    dashboard_url = "/teacher/dashboard" if role == "teacher" else "/dashboard"
    return templates.TemplateResponse(
        request,
        "feature_placeholder.html",
        {
            "title": title,
            "username": session["username"],
            "dashboard_url": dashboard_url,
        },
    )


CHAT_MESSAGE_MAX_LENGTH = 4000
CHAT_TITLE_MAX_LENGTH = 60
CHAT_AUTO_TITLE_LENGTH = 42
DEFAULT_CHAT_TITLE = "Новый чат"

_chat_schema_ready = False


def ensure_chat_schema() -> None:
    """Добавляет chat_sessions.title (название чата, задаётся переименованием).

    Выполняется один раз за процесс. ALTER запускается только если колонки
    ещё нет, поэтому пользователю БД без прав владельца таблицы он не нужен,
    когда миграция уже применена вручную (см. INTEGRATION_GUIDE.md).
    """
    global _chat_schema_ready
    if _chat_schema_ready:
        return

    conn = get_db_connection()
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'chat_sessions'
                  AND column_name = 'title'
                """
            )
            if cur.fetchone() is None:
                cur.execute("ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS title text")
    finally:
        conn.close()
    _chat_schema_ready = True


def get_chat_connection():
    ensure_chat_schema()
    return get_db_connection()


def derive_chat_title(text: str | None) -> str:
    """Название чата по первому сообщению (как в ветке tutor: до 42 символов)."""
    one_line = " ".join((text or "").split())
    if len(one_line) > CHAT_AUTO_TITLE_LENGTH:
        return one_line[:CHAT_AUTO_TITLE_LENGTH].rstrip() + "…"
    return one_line


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


CHAT_SELECT_SQL = """
    SELECT s.id,
           s.title,
           s.created_at,
           COALESCE(MAX(m.created_at), s.created_at) AS updated_at,
           COUNT(m.id) AS message_count,
           (
               SELECT f.text
               FROM messages f
               WHERE f.session_id = s.id AND f.sender = 'user'
               ORDER BY f.created_at ASC, f.id ASC
               LIMIT 1
           ) AS first_user_text
    FROM chat_sessions s
    LEFT JOIN messages m ON m.session_id = s.id
    WHERE s.user_id = %s
"""


def _chat_row_to_dict(row) -> dict:
    chat_id, title, created_at, updated_at, message_count, first_user_text = row
    return {
        "id": chat_id,
        "title": (title or "").strip()
        or derive_chat_title(first_user_text)
        or DEFAULT_CHAT_TITLE,
        "created_at": _iso(created_at),
        "updated_at": _iso(updated_at),
        "message_count": int(message_count),
    }


def list_chats(user_id: int) -> list[dict]:
    """Чаты пользователя: сначала недавно использованные."""
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                CHAT_SELECT_SQL
                + " GROUP BY s.id ORDER BY updated_at DESC NULLS LAST, s.id DESC",
                (user_id,),
            )
            return [_chat_row_to_dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_chat(user_id: int, chat_id: int) -> dict | None:
    """Чат пользователя или None, если его нет / он чужой."""
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                CHAT_SELECT_SQL + " AND s.id = %s GROUP BY s.id",
                (user_id, chat_id),
            )
            row = cur.fetchone()
            return _chat_row_to_dict(row) if row else None
    finally:
        conn.close()


def create_chat(user_id: int) -> tuple[int, bool]:
    """Создаёт чат. Если у пользователя уже есть пустой, возвращает его.

    Возвращает (id, created).
    """
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id
                FROM chat_sessions s
                WHERE s.user_id = %s
                  AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id)
                ORDER BY s.created_at DESC NULLS LAST, s.id DESC
                LIMIT 1
                """,
                (user_id,),
            )
            row = cur.fetchone()
            if row is not None:
                return row[0], False

            cur.execute(
                """
                INSERT INTO chat_sessions (user_id, created_at)
                VALUES (%s, CURRENT_TIMESTAMP)
                RETURNING id
                """,
                (user_id,),
            )
            chat_id = cur.fetchone()[0]
        conn.commit()
        return chat_id, True
    finally:
        conn.close()


def get_or_create_chat_session(user_id: int) -> int:
    """Последний активный чат пользователя; если чатов нет — создаёт новый."""
    chats = list_chats(user_id)
    if chats:
        return chats[0]["id"]
    return create_chat(user_id)[0]


def rename_chat(user_id: int, chat_id: int, title: str) -> bool:
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE chat_sessions SET title = %s WHERE id = %s AND user_id = %s",
                (title, chat_id, user_id),
            )
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def delete_chat(user_id: int, chat_id: int) -> bool:
    """Удаляет чат вместе с сообщениями (messages.session_id — ON DELETE CASCADE)."""
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM chat_sessions WHERE id = %s AND user_id = %s",
                (chat_id, user_id),
            )
            deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    finally:
        conn.close()


def get_chat_history(chat_session_id: int) -> list[dict]:
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, sender, text, created_at
                FROM messages
                WHERE session_id = %s
                ORDER BY created_at ASC, id ASC
                """,
                (chat_session_id,),
            )
            return [
                {
                    "id": message_id,
                    "sender": sender,
                    "text": text,
                    "created_at": _iso(created_at),
                }
                for message_id, sender, text, created_at in cur.fetchall()
            ]
    finally:
        conn.close()


def save_chat_message(chat_session_id: int, sender: str, text: str) -> dict:
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO messages (session_id, sender, text, created_at)
                VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                RETURNING id, created_at
                """,
                (chat_session_id, sender, text),
            )
            message_id, created_at = cur.fetchone()
        conn.commit()
        return {
            "id": message_id,
            "sender": sender,
            "text": text,
            "created_at": _iso(created_at),
        }
    finally:
        conn.close()


def truncate_chat_from(chat_session_id: int, message_id: int) -> bool:
    """Удаляет сообщение пользователя и всё, что после него (редактирование / «Повторить»).

    Возвращает False, если такого сообщения пользователя в этом чате нет.
    """
    conn = get_chat_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM messages
                WHERE id = %s AND session_id = %s AND sender = 'user'
                """,
                (message_id, chat_session_id),
            )
            if cur.fetchone() is None:
                return False
            cur.execute(
                "DELETE FROM messages WHERE session_id = %s AND id >= %s",
                (chat_session_id, message_id),
            )
        conn.commit()
        return True
    finally:
        conn.close()


def chat_auth_error(request: Request):
    """(session, None) для студента или (None, JSONResponse с ошибкой)."""
    session = get_session(request)
    if session is None:
        return None, JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Войдите, чтобы пользоваться чатом"},
        )
    if session["role"] != "student":
        return None, JSONResponse(
            status_code=403,
            content={"status": "error", "message": "Чат доступен только студентам"},
        )
    return session, None


def chat_error(status_code: int, message: str, **extra) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": "error", "message": message, **extra},
    )


CHAT_DB_ERROR = "Не удалось подключиться к PostgreSQL"
CHAT_NOT_FOUND = "Чат не найден"


@app.get("/chat", response_class=HTMLResponse)
def student_chat_page(request: Request, chat: int | None = None):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "student":
        return RedirectResponse(url="/teacher/dashboard", status_code=302)

    try:
        chats = list_chats(session["user_id"])
        active = next((item for item in chats if item["id"] == chat), None)
        if active is None:
            if chats:
                active = chats[0]
            else:
                new_id, _ = create_chat(session["user_id"])
                active = get_chat(session["user_id"], new_id)
                chats = [active]
        history = get_chat_history(active["id"])
    except psycopg2.Error:
        return templates.TemplateResponse(
            request,
            "chat.html",
            {
                "username": session["username"],
                "bootstrap": {
                    "chats": [],
                    "activeChatId": None,
                    "messages": [],
                    "maxLength": CHAT_MESSAGE_MAX_LENGTH,
                    "error": "Не удалось загрузить историю чата",
                },
            },
            status_code=503,
        )

    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "username": session["username"],
            "bootstrap": {
                "chats": chats,
                "activeChatId": active["id"],
                "messages": history,
                "maxLength": CHAT_MESSAGE_MAX_LENGTH,
                "error": None,
            },
        },
    )


@app.get("/api/chats")
def api_list_chats(request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error
    try:
        return JSONResponse(content={"chats": list_chats(session["user_id"])})
    except psycopg2.Error:
        return chat_error(503, CHAT_DB_ERROR)


@app.post("/api/chats")
def api_create_chat(request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error
    try:
        chat_id, created = create_chat(session["user_id"])
        chat = get_chat(session["user_id"], chat_id)
    except psycopg2.Error:
        return chat_error(503, CHAT_DB_ERROR)
    return JSONResponse(
        status_code=201 if created else 200,
        content={"chat": chat, "created": created},
    )


@app.get("/api/chats/{chat_id}")
def api_get_chat(chat_id: int, request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error
    try:
        chat = get_chat(session["user_id"], chat_id)
        if chat is None:
            return chat_error(404, CHAT_NOT_FOUND)
        messages = get_chat_history(chat_id)
    except psycopg2.Error:
        return chat_error(503, CHAT_DB_ERROR)
    return JSONResponse(content={"chat": chat, "messages": messages})


@app.patch("/api/chats/{chat_id}")
def api_rename_chat(chat_id: int, payload: ChatRenameRequest, request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error
    title = " ".join(payload.title.split())
    if not title:
        return chat_error(400, "Введите название чата")
    title = title[:CHAT_TITLE_MAX_LENGTH]
    try:
        if not rename_chat(session["user_id"], chat_id, title):
            return chat_error(404, CHAT_NOT_FOUND)
        chat = get_chat(session["user_id"], chat_id)
    except psycopg2.Error:
        return chat_error(503, CHAT_DB_ERROR)
    return JSONResponse(content={"chat": chat})


@app.delete("/api/chats/{chat_id}")
def api_delete_chat(chat_id: int, request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error
    try:
        if not delete_chat(session["user_id"], chat_id):
            return chat_error(404, CHAT_NOT_FOUND)
    except psycopg2.Error:
        return chat_error(503, CHAT_DB_ERROR)
    return JSONResponse(content={"status": "ok"})


@app.get("/api/chat/status")
async def chat_status(request: Request):
    """Состояние Tutor для индикатора в чате: ready / not_configured / offline."""
    _session, error = chat_auth_error(request)
    if error:
        return error

    missing = [
        name
        for name in ("LANGFLOW_FLOW_ID", "LANGFLOW_API_KEY", "TIMEWEB_AI_API_KEY")
        if not os.getenv(name, "").strip()
    ]
    if not CourseGuard.model():
        missing.append("GUARDRAILS_MODEL")
    if missing:
        return JSONResponse(content={"state": "not_configured", "missing": missing})

    base_url = os.getenv("LANGFLOW_BASE_URL", "http://localhost:7860").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{base_url}/health")
            ready = response.is_success and await CourseGuard.available(client)
        state = "ready" if ready else "offline"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, AttributeError):
        state = "offline"
    return JSONResponse(content={"state": state, "missing": []})


async def await_unless_disconnected(request: Request, coro):
    """Ждёт coro; если браузер оборвал запрос («Остановить»), отменяет его.

    Возвращает (результат, False) или (None, True), если клиент отключился.
    Так оборванный запрос не оставляет в чате «осиротевший» ответ Tutor.
    """
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.5)
            if done:
                return task.result(), False
            if await request.is_disconnected():
                task.cancel()
                return None, True
    except asyncio.CancelledError:
        task.cancel()
        raise


@app.post("/api/chat")
async def chat(payload: ChatRequest, request: Request):
    session, error = chat_auth_error(request)
    if error:
        return error

    message = payload.message.strip()
    if not message:
        return chat_error(400, "Введите сообщение")
    if len(message) > CHAT_MESSAGE_MAX_LENGTH:
        return chat_error(
            400,
            f"Сообщение слишком длинное — сократите его до {CHAT_MESSAGE_MAX_LENGTH} символов",
        )

    try:
        if payload.chat_id is not None:
            if get_chat(session["user_id"], payload.chat_id) is None:
                return chat_error(404, CHAT_NOT_FOUND)
            chat_session_id = payload.chat_id
        else:
            chat_session_id = get_or_create_chat_session(session["user_id"])

        # Редактирование / «Повторить»: убираем старый вопрос и всё после него.
        if payload.replace_from is not None and not truncate_chat_from(
            chat_session_id, payload.replace_from
        ):
            return chat_error(404, "Сообщение не найдено")

        langflow_session_id = f"chat-{chat_session_id}"
        blocked = CourseGuard.hard_check(message, "input")
        stored = "[Сообщение скрыто фильтром безопасности]" if blocked else message
        user_message = save_chat_message(chat_session_id, "user", stored)
    except psycopg2.Error:
        return chat_error(503, "Не удалось сохранить сообщение в PostgreSQL")

    try:
        if blocked:
            bot_reply, disconnected = CourseGuard.REFUSALS[blocked], False
        else:
            bot_reply, disconnected = await await_unless_disconnected(
                request, get_ai_response(message, session["user_id"], langflow_session_id)
            )
        if disconnected:
            # Клиент ушёл — ответ никому не нужен. Вопрос остаётся в истории.
            return chat_error(499, "Запрос остановлен", chat_id=chat_session_id)
    except HTTPException as exc:
        # Вопрос уже сохранён: отдаём его id, чтобы клиент мог предложить «Повторить».
        return chat_error(
            exc.status_code,
            str(exc.detail),
            detail=str(exc.detail),
            chat_id=chat_session_id,
            message_id=user_message["id"],
        )

    try:
        bot_message = save_chat_message(chat_session_id, "ai", bot_reply)
        chat_info = get_chat(session["user_id"], chat_session_id)
    except psycopg2.Error:
        return chat_error(
            503,
            "Ответ получен, но не удалось сохранить его в PostgreSQL",
            chat_id=chat_session_id,
            message_id=user_message["id"],
        )

    return JSONResponse(
        content={
            "response": bot_reply,
            "chat": chat_info,
            "user_message": user_message,
            "bot_message": bot_message,
        }
    )


@app.get("/teacher/queue", response_class=HTMLResponse)
def teacher_queue_page(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "teacher":
        return RedirectResponse(url="/dashboard", status_code=302)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, u.username, s.created_at,
                       CASE
                           WHEN s.status = 'on_check' THEN 'На проверке'
                           ELSE s.status
                       END
                FROM submissions AS s
                JOIN users AS u ON u.id = s.student_id
                WHERE u.role = 'student'
                  AND s.status IN ('На проверке', 'on_check')
                ORDER BY s.created_at
                """
            )
            rows = cur.fetchall()
        works = [
            {
                "id": work_id,
                "student": student,
                "date": created_at.strftime("%d.%m.%Y %H:%M"),
                "status": status,
            }
            for work_id, student, created_at, status in rows
        ]
    finally:
        conn.close()
    return templates.TemplateResponse(
        request,
        "teacher_queue.html",
        {"username": session["username"], "works": works},
    )


@app.get("/teacher/review/{work_id}", response_class=HTMLResponse)
def teacher_review_page(work_id: int, request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "teacher":
        return RedirectResponse(url="/dashboard", status_code=302)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.username, s.file, s.status
                FROM submissions AS s
                JOIN users AS u ON u.id = s.student_id
                WHERE s.id = %s
                """,
                (work_id,),
            )
            row = cur.fetchone()
            cur.execute(
                """
                SELECT f.text
                FROM grades AS g
                JOIN feedbacks AS f ON f.id = g.feedback_id
                WHERE g.submission_id = %s
                ORDER BY g.created_at DESC, g.id DESC
                """,
                (work_id,),
            )
            review_rows = cur.fetchall()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="Работа не найдена")

    student, file_value, status = row
    submission_file = parse_submission_file(file_value)
    review_summary = None
    review_sections = []
    for (feedback_text,) in review_rows:
        feedback_view = parse_feedback_text(feedback_text)
        if feedback_view and feedback_view["kind"] == "reviewer":
            review_summary = feedback_text
            review_sections = feedback_view["sections"]
            break
    review_checklist = [{**section, "evidence": ""} for section in review_sections]
    review_stats = summarize_review(review_checklist, review_summary) if review_checklist else None
    return templates.TemplateResponse(
        request,
        "teacher_review.html",
        {
            "username": session["username"],
            "work_id": work_id,
            "student": student,
            "submission": submission_file,
            "status": status,
            "review_checklist": review_checklist,
            "review_summary": review_summary,
            "review_stats": review_stats,
        },
    )


@app.post("/api/submissions/{submission_id}/review")
def review_submission(
    submission_id: int, payload: ReviewRequest, request: Request
):
    session = get_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Войдите, чтобы проверять работы"},
        )
    if session["role"] != "teacher":
        return JSONResponse(
            status_code=403,
            content={"status": "error", "message": "Проверять работы могут только преподаватели"},
        )

    decisions = {
        "approved": ("Проверено", "Допустить"),
        "revision": ("На доработке", "На доработку"),
    }
    if payload.decision not in decisions:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Некорректное решение"},
        )

    status, decision_label = decisions[payload.decision]
    feedback_text = f"Решение: {decision_label}"
    comment = payload.comment.strip()
    if comment:
        feedback_text += f"\n\nКомментарий преподавателя:\n{comment}"

    try:
        conn = get_db_connection()
    except psycopg2.OperationalError:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось подключиться к PostgreSQL"},
        )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT student_id, status FROM submissions WHERE id = %s FOR UPDATE",
                (submission_id,),
            )
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return JSONResponse(
                    status_code=404,
                    content={"status": "error", "message": "Работа не найдена"},
                )
            student_id, current_status = row
            if current_status != "На проверке":
                conn.rollback()
                return JSONResponse(
                    status_code=409,
                    content={"status": "error", "message": "Эта работа уже проверена"},
                )

            cur.execute(
                "INSERT INTO feedbacks (text) VALUES (%s) RETURNING id",
                (feedback_text,),
            )
            feedback_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO grades (
                    student_id, submission_id, feedback_id, final_score,
                    graded_by, created_at
                )
                VALUES (%s, %s, %s, NULL, %s, CURRENT_TIMESTAMP)
                """,
                (student_id, submission_id, feedback_id, session["user_id"]),
            )
            cur.execute(
                "UPDATE submissions SET status = %s WHERE id = %s",
                (status, submission_id),
            )
        conn.commit()
    finally:
        conn.close()

    return JSONResponse(content={"status": "ok", "submission_status": status})


@app.get("/teacher/students", response_class=HTMLResponse)
def teacher_students_page(request: Request):
    session = get_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=302)
    if session["role"] != "teacher":
        return RedirectResponse(url="/dashboard", status_code=302)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.username, u.role, COUNT(s.id)
                FROM users AS u
                LEFT JOIN submissions AS s ON s.student_id = u.id
                WHERE u.role = 'student'
                GROUP BY u.id, u.username, u.role
                ORDER BY u.username
                """
            )
            students = [
                {
                    "username": username,
                    "role": role,
                    "submissions_count": submissions_count,
                }
                for username, role, submissions_count in cur.fetchall()
            ]
    finally:
        conn.close()
    return templates.TemplateResponse(
        request,
        "teacher_students.html",
        {"username": session["username"], "students": students},
    )


@app.get("/api/logout")
def logout(request: Request):
    token = request.cookies.get("session_token")
    if token:
        sessions.pop(token, None)

    response = JSONResponse(content={"status": "ok"})
    response.delete_cookie("session_token")
    return response


def ensure_reviewer_schema() -> None:
    conn = get_db_connection()
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE grades ALTER COLUMN final_score DROP NOT NULL")
            cur.execute("ALTER TABLE grades ALTER COLUMN graded_by DROP NOT NULL")
            cur.execute("ALTER TYPE status ADD VALUE IF NOT EXISTS 'На проверке'")
            cur.execute("ALTER TYPE status ADD VALUE IF NOT EXISTS 'На доработке'")
            cur.execute("ALTER TYPE status ADD VALUE IF NOT EXISTS 'Проверено'")
    finally:
        conn.close()


@app.post("/api/submissions")
async def create_submission(request: Request, file: UploadFile = File(...)):
    session = get_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Войдите, чтобы загрузить работу"},
        )
    if session["role"] != "student":
        return JSONResponse(
            status_code=403,
            content={"status": "error", "message": "Загружать работы могут только студенты"},
        )

    filename = Path(file.filename or "").name
    extension = Path(filename).suffix.lower()
    if extension not in {".pdf", ".docx"}:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Поддерживаются только файлы PDF и DOCX"},
        )

    with tempfile.TemporaryDirectory(prefix="student-submission-") as temp_dir:
        uploaded_file = Path(temp_dir) / f"submission{extension}"
        with uploaded_file.open("wb") as destination:
            shutil.copyfileobj(file.file, destination)

        if uploaded_file.stat().st_size == 0:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "Файл пуст"},
            )

        try:
            if extension == ".pdf":
                extracted_text = "\n".join(
                    page.extract_text() or "" for page in PdfReader(uploaded_file).pages
                )
            else:
                document = Document(uploaded_file)
                document_text = [paragraph.text for paragraph in document.paragraphs]
                document_text.extend(
                    cell.text
                    for table in document.tables
                    for row in table.rows
                    for cell in row.cells
                )
                extracted_text = "\n".join(document_text)
            stored_file = json.dumps(
                {
                    "filename": filename,
                    "content": extracted_text.replace("\x00", ""),
                },
                ensure_ascii=False,
            )
        except (PdfReadError, ValueError, OSError, EOFError, PackageNotFoundError, BadZipFile):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "Не удалось прочитать файл"},
            )

    try:
        ensure_reviewer_schema()
        conn = get_db_connection()
    except psycopg2.OperationalError:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось подключиться к PostgreSQL"},
        )

    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET telegram_id = %s WHERE id = %s",
                (session["user_id"], session["user_id"]),
            )
        conn.commit()
    except psycopg2.Error:
        conn.rollback()
        conn.close()
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось привязать пользователя к Reviewer"},
        )
    finally:
        conn.close()

    reviewer_result = await get_reviewer_response(
        extracted_text.replace("\x00", ""),
        session["user_id"],
    )

    if reviewer_result.get("processing_status") == "error":
        submission_id = reviewer_result.get("submission_id")
        return JSONResponse(
            status_code=502,
            content={
                "status": "error",
                "message": "Reviewer не смог проверить работу",
                "error_code": reviewer_result.get("error_code", "unknown"),
            },
        )

    submission_id = reviewer_result.get("submission_id")
    if type(submission_id) is not int or submission_id <= 0:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Reviewer не вернул идентификатор работы"},
        )

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET file = %s, status = %s
                WHERE id = %s AND student_id = %s
                """,
                (stored_file, "На проверке", submission_id, session["user_id"]),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return JSONResponse(
                    status_code=502,
                    content={"status": "error", "message": "Не удалось связать проверку с загрузкой"},
                )
        conn.commit()
    except psycopg2.Error:
        conn.rollback()
        return JSONResponse(
            status_code=503,
            content={"status": "error", "message": "Не удалось сохранить результат Reviewer в PostgreSQL"},
        )
    finally:
        conn.close()

    return JSONResponse(
        content={
            "status": "ok",
            "submission_id": submission_id,
            "processing_status": "completed",
        }
    )


submission_routes = [
    route
    for route in app.router.routes
    if getattr(route, "path", None) == "/api/submissions"
    and "POST" in getattr(route, "methods", set())
]
if len(submission_routes) > 1:
    for duplicate_route in submission_routes[:-1]:
        app.router.routes.remove(duplicate_route)
