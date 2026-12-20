/*
 * Чистые функции для страницы проверки работы (teacher_review.html).
 * Не зависят от DOM, поэтому работают и в браузере (window.ReviewUtils),
 * и в Node.js (require) — см. tests/js/review_utils.test.js.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.ReviewUtils = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Кавычки и многоточия, которые модель иногда добавляет вокруг цитаты.
  const WRAPPERS = /^[\s"'«»“”„‘’.…]+|[\s"'«»“”„‘’.…]+$/g;

  /**
   * Схлопывает пробелы и приводит к нижнему регистру, запоминая для каждого
   * символа нормализованной строки его позицию в исходной.
   */
  function normalizeWithMap(text) {
    let normalized = "";
    const map = [];
    let previousWasSpace = true; // убирает ведущие пробелы
    for (let i = 0; i < text.length; i += 1) {
      const char = text[i];
      if (/\s/.test(char)) {
        if (!previousWasSpace) {
          normalized += " ";
          map.push(i);
          previousWasSpace = true;
        }
        continue;
      }
      previousWasSpace = false;
      for (const lowered of char.toLowerCase()) {
        normalized += lowered;
        map.push(i);
      }
    }
    return { normalized, map };
  }

  /**
   * Ищет цитату Reviewer в тексте работы.
   * Сначала точное совпадение, затем — с игнорированием регистра, переносов
   * строк и обрамляющих кавычек/многоточий.
   * Возвращает { start, end } (индексы в исходной строке) или null.
   */
  function findFragmentRange(text, fragment) {
    if (typeof text !== "string" || typeof fragment !== "string") return null;
    if (!fragment.trim()) return null;

    const exact = text.indexOf(fragment);
    if (exact !== -1) return { start: exact, end: exact + fragment.length };

    const query = normalizeWithMap(fragment.replace(WRAPPERS, "")).normalized.trim();
    if (!query) return null;

    const { normalized, map } = normalizeWithMap(text);
    const index = normalized.indexOf(query);
    if (index === -1) return null;

    return { start: map[index], end: map[index + query.length - 1] + 1 };
  }

  /**
   * Черновик комментария студенту из рекомендаций ИИ.
   * items: [{ title, recommendation }]
   */
  function buildCommentDraft(items) {
    const usable = (items || []).filter(
      (item) => item && item.title && item.recommendation && item.recommendation.trim()
    );
    if (!usable.length) return "";
    const lines = usable.map(
      (item, index) => `${index + 1}. ${item.title}: ${item.recommendation.trim()}`
    );
    return `Что нужно доработать:\n${lines.join("\n")}`;
  }

  /** Склеивает черновик с уже написанным текстом, не затирая его. */
  function appendDraft(current, draft) {
    const existing = (current || "").trim();
    if (!draft) return existing;
    if (existing.includes(draft)) return existing;
    return existing ? `${existing}\n\n${draft}` : draft;
  }

  /** Фильтр карточек: "all" | "attention" | "ok". */
  function matchesFilter(filter, verdictClass) {
    if (filter === "attention") return verdictClass !== "ok";
    if (filter === "ok") return verdictClass === "ok";
    return true;
  }

  return { normalizeWithMap, findFragmentRange, buildCommentDraft, appendDraft, matchesFilter };
});
