/*
 * Чистые функции для чата с Tutor (chat.js).
 * Работают и в браузере (window.ChatUtils), и в Node.js (require) —
 * см. tests/js/chat_utils.test.js.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.ChatUtils = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Ответ длиннее этих порогов сворачивается: «Показать полностью».
  const COLLAPSE_MAX_CHARS = 520;
  const COLLAPSE_MAX_LINES = 9;

  const MAX_MESSAGE_LENGTH = 4000;
  const MAX_TITLE_LENGTH = 60;
  const AUTO_TITLE_LENGTH = 42;
  const DEFAULT_CHAT_TITLE = "Новый чат";

  const SUGGESTIONS = [
    "Объясни, что такое ESG",
    "С чего начать работу над кейсом?",
    "Какие материалы курса помогут разобраться в системном подходе?",
    "Помоги составить план самостоятельной работы",
  ];

  const GREETING =
    "Здравствуйте! Я ваш ИИ-помощник по курсу «Устойчивое развитие». " +
    "Могу объяснить сложные термины, помочь с планом кейса или подсказать, где искать информацию. " +
    "Чем я могу вам помочь?";

  // ---------------------------------------------------------------------
  // Источники
  // ---------------------------------------------------------------------

  const SOURCES_LINE = /^\s*Источники:\s*(.*)$/;
  // «## ✏️ Материалы курса» — блок, который строит sources_formatter.py.
  const COURSE_MATERIALS_HEADING = /^\s*#{1,6}\s*[^\p{L}\p{N}\s]*\s*Материалы курса\s*$/iu;
  const LIST_ITEM = /^\s*(?:[-*•]|\d+[.)])\s+(.+)$/;
  const MD_LINK = /^\[([^\]]+)\]\(([^)\s]+)\)\s*(.*)$/;
  const LINK_ANYWHERE = /\[([^\]]+)\]\(([^)\s]+)\)/;
  const HR_LINE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
  const LIST_LABEL = /^\s*\*{0,2}\s*Разделы для изучения\s*:?\s*\*{0,2}\s*$/i;
  const CITATION_LINE = /^\s*Ответ составлен на основе[^:]*:\s*(.*)$/i;

  const SOURCES_TITLE = "Источники";
  const MATERIALS_TITLE = "Материалы курса";

  /** Ссылка пригодна для href: только http(s) и mailto. */
  function safeUrl(url) {
    if (typeof url !== "string") return null;
    const value = url.trim();
    return /^(?:https?:\/\/|mailto:)\S+$/i.test(value) ? value : null;
  }

  /** Делит «A, B; [C, D](url)» по запятым и «;» вне квадратных/круглых скобок. */
  function splitInlineSources(value) {
    const parts = [];
    let depthSquare = 0;
    let depthRound = 0;
    let current = "";
    for (const char of value) {
      if (char === "[") depthSquare += 1;
      else if (char === "]") depthSquare = Math.max(0, depthSquare - 1);
      else if (char === "(") depthRound += 1;
      else if (char === ")") depthRound = Math.max(0, depthRound - 1);

      if ((char === "," || char === ";") && depthSquare === 0 && depthRound === 0) {
        parts.push(current);
        current = "";
      } else {
        current += char;
      }
    }
    parts.push(current);
    return parts.map((part) => part.trim()).filter(Boolean);
  }

  /** «[1.1. Раздел](url) — с. 12» → { text, url, note }; без ссылки url = null. */
  function parseSourceItem(raw) {
    const value = String(raw || "").trim();
    const link = value.match(MD_LINK);
    if (link) {
      const note = link[3].replace(/^[—–-]\s*/, "").trim();
      return { text: link[1].trim(), url: safeUrl(link[2]), note: note || null };
    }
    return { text: value.replace(/[*_`]/g, "").trim(), url: null, note: null };
  }

  function plainSourceLabel(item) {
    return item.note ? `${item.text} — ${item.note}` : item.text;
  }

  function parseCitation(raw) {
    const value = String(raw || "").trim();
    if (!value) return null;
    const link = value.match(LINK_ANYWHERE);
    if (link) return { text: link[1].trim(), url: safeUrl(link[2]) };
    return { text: value.replace(/[*_`]/g, "").trim(), url: null };
  }

  function finishSources(lines, from, to, items, extra) {
    const before = lines.slice(0, from);
    // Разделитель «---» перед блоком принадлежит блоку, а не ответу.
    while (before.length && !before[before.length - 1].trim()) before.pop();
    if (before.length && HR_LINE.test(before[before.length - 1])) before.pop();
    const after = lines.slice(to).join("\n").trim();
    const body = [before.join("\n").trim(), after].filter(Boolean).join("\n\n");
    return {
      body,
      sources: items.map(plainSourceLabel),
      sourceItems: items,
      sourcesTitle: extra.title,
      citation: extra.citation || null,
    };
  }

  /**
   * Новый формат (sources_formatter.py):
   *   ---
   *   ## ✏️ Материалы курса
   *   Ответ составлен на основе учебного пособия: [Название](url)
   *
   *   **Разделы для изучения:**
   *   - [1.1. Раздел](url#page=14) — с. 12
   *   - 0.1. Раздел без ссылки
   * Примечание после списка остаётся в теле ответа.
   */
  function parseCourseMaterials(lines) {
    let headingIndex = -1;
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      if (COURSE_MATERIALS_HEADING.test(lines[i])) {
        headingIndex = i;
        break;
      }
    }
    if (headingIndex === -1) return null;

    const items = [];
    let citation = null;
    let cursor = headingIndex + 1;
    for (; cursor < lines.length; cursor += 1) {
      const line = lines[cursor];
      if (!line.trim() || LIST_LABEL.test(line)) continue;

      const cite = line.match(CITATION_LINE);
      if (cite && !citation) {
        citation = parseCitation(cite[1]);
        continue;
      }
      const item = line.match(LIST_ITEM);
      if (item) {
        items.push(parseSourceItem(item[1]));
        continue;
      }
      break; // первая посторонняя строка — это уже примечание к ответу
    }

    if (!items.length && !citation) return null;
    return finishSources(lines, headingIndex, cursor, items, {
      title: MATERIALS_TITLE,
      citation,
    });
  }

  /**
   * Старые форматы:
   *   «Источники: Документ №3, Документ №5»
   *   «Источники:\n- Документ №3\n- [Раздел](url) — с. 12»
   * Предупреждения после списка («Не удалось проверить…») остаются в теле.
   */
  function parseSourcesLine(lines) {
    let headerIndex = -1;
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      if (SOURCES_LINE.test(lines[i])) {
        headerIndex = i;
        break;
      }
    }
    if (headerIndex === -1) return null;

    const items = splitInlineSources(lines[headerIndex].match(SOURCES_LINE)[1]).map(
      parseSourceItem
    );
    let cursor = headerIndex + 1;
    while (cursor < lines.length) {
      const item = lines[cursor].match(LIST_ITEM);
      if (!item) break;
      items.push(parseSourceItem(item[1]));
      cursor += 1;
    }

    if (!items.length) return null;
    return finishSources(lines, headerIndex, cursor, items, { title: SOURCES_TITLE });
  }

  /**
   * Отделяет блок источников от тела ответа.
   * Возвращает { body, sources: string[], sourceItems, sourcesTitle, citation }:
   *   sources     — текстовые подписи (для совместимости и копирования);
   *   sourceItems — [{ text, url|null, note|null }] для чипов-ссылок;
   *   citation    — { text, url|null } «Ответ составлен на основе…» или null.
   */
  function parseAnswer(text) {
    const source = typeof text === "string" ? text.replace(/\r\n?/g, "\n") : "";
    const lines = source.split("\n");
    const parsed = parseCourseMaterials(lines) || parseSourcesLine(lines);
    if (parsed) return parsed;
    return {
      body: source.trim(),
      sources: [],
      sourceItems: [],
      sourcesTitle: SOURCES_TITLE,
      citation: null,
    };
  }

  // ---------------------------------------------------------------------
  // Свёртка длинных ответов
  // ---------------------------------------------------------------------

  /** Нужно ли сворачивать длинный ответ. */
  function shouldCollapse(body, options) {
    const maxChars = (options && options.maxChars) || COLLAPSE_MAX_CHARS;
    const maxLines = (options && options.maxLines) || COLLAPSE_MAX_LINES;
    if (typeof body !== "string") return false;
    const lineCount = body.split("\n").filter((line) => line.trim()).length;
    return body.length > maxChars || lineCount > maxLines;
  }

  /** Примерное время чтения для подсказки на кнопке («≈ 40 сек»). */
  function readingSeconds(body) {
    const words = (body || "").trim().split(/\s+/).filter(Boolean).length;
    return Math.max(5, Math.round((words / 180) * 60));
  }

  // ---------------------------------------------------------------------
  // Чаты
  // ---------------------------------------------------------------------

  /** Название чата по первому сообщению (до 42 символов, как в Tutor). */
  function titleFrom(text) {
    const oneLine = String(text || "").replace(/\s+/g, " ").trim();
    return oneLine.length > AUTO_TITLE_LENGTH
      ? `${oneLine.slice(0, AUTO_TITLE_LENGTH).trimEnd()}…`
      : oneLine;
  }

  /** Нормализует новое название при переименовании: пробелы, длина. */
  function normalizeTitle(text) {
    return String(text || "").replace(/\s+/g, " ").trim().slice(0, MAX_TITLE_LENGTH);
  }

  function toDate(value) {
    if (value instanceof Date) return value;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function pad(number) {
    return String(number).padStart(2, "0");
  }

  /** «14:05» */
  function formatTime(value) {
    const date = toDate(value);
    return date ? `${pad(date.getHours())}:${pad(date.getMinutes())}` : "";
  }

  const MONTHS = [
    "янв.", "февр.", "мар.", "апр.", "мая", "июн.",
    "июл.", "авг.", "сент.", "окт.", "нояб.", "дек.",
  ];

  /** «Сегодня» / «Вчера» / «3 мар.» */
  function formatDay(value, now) {
    const date = toDate(value);
    if (!date) return "";
    const reference = toDate(now || new Date());
    const startOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const diffDays = Math.round((startOf(reference) - startOf(date)) / 86400000);
    if (diffDays === 0) return "Сегодня";
    if (diffDays === 1) return "Вчера";
    return `${date.getDate()} ${MONTHS[date.getMonth()]}`;
  }

  // ---------------------------------------------------------------------
  // Ввод
  // ---------------------------------------------------------------------

  /** Счётчик символов показываем после 80 % лимита. */
  function shouldShowCounter(length, max) {
    return length > (max || MAX_MESSAGE_LENGTH) * 0.8;
  }

  /**
   * Что делать по Enter. IME (isComposing) и Shift+Enter не отправляют.
   * Возвращает "send" | "newline".
   */
  function enterAction(event) {
    if (!event || event.key !== "Enter") return "newline";
    if (event.shiftKey || event.isComposing || event.keyCode === 229) return "newline";
    return "send";
  }

  // ---------------------------------------------------------------------
  // Ошибки и состояние сервиса
  // ---------------------------------------------------------------------

  /**
   * Понятная ошибка с подсказкой, что делать.
   * status — HTTP-код (0 — нет связи с сервером), message — текст с сервера.
   * Возвращает { title, hint, retryable }.
   */
  function describeError(status, message) {
    const text = String(message || "").trim();
    if (status === 0) {
      return {
        title: "Нет связи с сервером",
        hint: "Проверьте интернет-соединение и нажмите «Повторить».",
        retryable: true,
      };
    }
    if (status === 499) {
      return {
        title: "Запрос остановлен",
        hint: "Вопрос сохранён — нажмите «Повторить», чтобы отправить его снова.",
        retryable: true,
      };
    }
    if (status === 401) {
      return {
        title: "Сессия истекла",
        hint: "Войдите в систему заново.",
        retryable: false,
      };
    }
    if (status === 400) {
      return { title: text || "Некорректное сообщение", hint: "", retryable: false };
    }
    if (status === 404) {
      return { title: text || "Не найдено", hint: "Обновите страницу.", retryable: false };
    }
    if (status === 503 && /не настроена/i.test(text)) {
      return {
        title: "Tutor ещё не настроен",
        hint: "Администратору нужно заполнить LANGFLOW_FLOW_ID и LANGFLOW_API_KEY в .env.",
        retryable: false,
      };
    }
    if (status === 503 && /время ожидания/i.test(text)) {
      return {
        title: "Tutor долго не отвечает",
        hint: "Попробуйте ещё раз или задайте вопрос короче.",
        retryable: true,
      };
    }
    if (status === 503) {
      return {
        title: text || "Сервис временно недоступен",
        hint: "Попробуйте повторить запрос чуть позже.",
        retryable: true,
      };
    }
    if (status === 502) {
      return {
        title: text || "Tutor вернул ошибку",
        hint: "Попробуйте повторить запрос. Если ошибка повторяется — сообщите администратору.",
        retryable: true,
      };
    }
    return {
      title: text || "Не удалось получить ответ",
      hint: "Попробуйте повторить запрос.",
      retryable: true,
    };
  }

  /** Подпись и тон индикатора состояния Tutor. */
  function serviceBadge(state) {
    switch (state) {
      case "ready":
        return { label: "Tutor онлайн", tone: "ready" };
      case "not_configured":
        return { label: "Требуется настройка", tone: "warn" };
      case "offline":
        return { label: "Нет связи", tone: "error" };
      default:
        return { label: "Проверка…", tone: "checking" };
    }
  }

  return {
    COLLAPSE_MAX_CHARS,
    COLLAPSE_MAX_LINES,
    MAX_MESSAGE_LENGTH,
    MAX_TITLE_LENGTH,
    DEFAULT_CHAT_TITLE,
    SUGGESTIONS,
    GREETING,
    safeUrl,
    parseAnswer,
    shouldCollapse,
    readingSeconds,
    titleFrom,
    normalizeTitle,
    formatTime,
    formatDay,
    shouldShowCounter,
    enterAction,
    describeError,
    serviceBadge,
  };
});
