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

  const SOURCES_LINE = /^\s*Источники:\s*(.*)$/;
  const LIST_ITEM = /^\s*(?:[-*•]|\d+[.)])\s+(.+)$/;

  function splitInlineSources(value) {
    return value
      .split(/[;,]/)
      .map((part) => part.trim())
      .filter(Boolean);
  }

  /**
   * Отделяет блок «Источники» от тела ответа.
   * Понимает оба формата:
   *   новый:  «Источники: Документ №3, Документ №5»
   *   старый: «Источники:\n- Документ №3\n- Документ №5»
   * Предупреждения после списка («Не удалось проверить…») остаются в теле.
   * Возвращает { body, sources: string[] }.
   */
  function parseAnswer(text) {
    const source = typeof text === "string" ? text.replace(/\r\n?/g, "\n") : "";
    const lines = source.split("\n");

    let headerIndex = -1;
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      if (SOURCES_LINE.test(lines[i])) {
        headerIndex = i;
        break;
      }
    }
    if (headerIndex === -1) return { body: source.trim(), sources: [] };

    const sources = splitInlineSources(lines[headerIndex].match(SOURCES_LINE)[1]);
    let cursor = headerIndex + 1;
    while (cursor < lines.length) {
      const item = lines[cursor].match(LIST_ITEM);
      if (!item) break;
      sources.push(item[1].trim());
      cursor += 1;
    }

    if (!sources.length) return { body: source.trim(), sources: [] };

    const before = lines.slice(0, headerIndex).join("\n").trim();
    const after = lines.slice(cursor).join("\n").trim();
    const body = [before, after].filter(Boolean).join("\n\n");
    return { body, sources };
  }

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

  return {
    COLLAPSE_MAX_CHARS,
    COLLAPSE_MAX_LINES,
    parseAnswer,
    shouldCollapse,
    readingSeconds,
  };
});
