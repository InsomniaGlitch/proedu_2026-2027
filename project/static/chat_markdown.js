/*
 * Безопасный Markdown-рендер для ответов Tutor (DOM, без innerHTML).
 * Работает в браузере (window.ChatMarkdown) и в Node.js c jsdom (require).
 * Поддерживает: заголовки, списки, таблицы (GFM), цитаты, код с кнопкой
 * «Копировать», ссылки http(s)/mailto (открываются в новой вкладке).
 * Сырой HTML не исполняется.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.ChatMarkdown = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const INLINE_PATTERN =
    /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|~~[^~]+~~|\*[^*]+\*|_[^_]+_|\[[^\]]+\]\((?:https?:\/\/|mailto:)[^)\s]+\))/g;
  const TABLE_SEPARATOR = /^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)+\|?\s*$/;

  function appendInline(container, text) {
    const doc = container.ownerDocument;
    let lastIndex = 0;

    for (const match of text.matchAll(INLINE_PATTERN)) {
      if (match.index > lastIndex) {
        container.append(doc.createTextNode(text.slice(lastIndex, match.index)));
      }

      const token = match[0];
      if (token.startsWith("`")) {
        const code = doc.createElement("code");
        code.textContent = token.slice(1, -1);
        container.append(code);
      } else if (token.startsWith("~~")) {
        const del = doc.createElement("del");
        del.textContent = token.slice(2, -2);
        container.append(del);
      } else if (token.startsWith("**") || token.startsWith("__")) {
        const strong = doc.createElement("strong");
        strong.textContent = token.slice(2, -2);
        container.append(strong);
      } else if (token.startsWith("*") || token.startsWith("_")) {
        const em = doc.createElement("em");
        em.textContent = token.slice(1, -1);
        container.append(em);
      } else if (token.startsWith("[")) {
        const linkMatch = token.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
        if (linkMatch) {
          const link = doc.createElement("a");
          link.href = linkMatch[2];
          link.textContent = linkMatch[1];
          link.rel = "noopener noreferrer";
          link.target = "_blank";
          container.append(link);
        }
      }
      lastIndex = match.index + token.length;
    }

    if (lastIndex < text.length) {
      container.append(doc.createTextNode(text.slice(lastIndex)));
    }
  }

  function splitRow(line) {
    let value = line.trim();
    if (value.startsWith("|")) value = value.slice(1);
    if (value.endsWith("|")) value = value.slice(0, -1);
    return value.split("|").map((cell) => cell.trim());
  }

  function isTableStart(lines, index) {
    return (
      index + 1 < lines.length &&
      lines[index].includes("|") &&
      TABLE_SEPARATOR.test(lines[index + 1])
    );
  }

  function copyToClipboard(text) {
    const nav = typeof navigator !== "undefined" ? navigator : null;
    if (nav && nav.clipboard && nav.clipboard.writeText) {
      return nav.clipboard.writeText(text);
    }
    return Promise.reject(new Error("clipboard unavailable"));
  }

  function buildCodeBlock(doc, language, codeText) {
    const wrapper = doc.createElement("div");
    wrapper.className = "md-code";

    const head = doc.createElement("div");
    head.className = "md-code-head";
    const lang = doc.createElement("span");
    lang.textContent = language || "код";
    const button = doc.createElement("button");
    button.type = "button";
    button.className = "md-code-copy";
    button.textContent = "Копировать";
    button.addEventListener("click", () => {
      copyToClipboard(codeText).then(
        () => {
          button.textContent = "Скопировано";
          setTimeout(() => {
            button.textContent = "Копировать";
          }, 1800);
        },
        () => {
          /* буфер обмена недоступен */
        }
      );
    });
    head.append(lang, button);

    const pre = doc.createElement("pre");
    const code = doc.createElement("code");
    code.textContent = codeText;
    pre.append(code);

    wrapper.append(head, pre);
    return wrapper;
  }

  function renderMarkdown(container, markdown) {
    const doc = container.ownerDocument;
    container.replaceChildren();
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (!line.trim()) {
        i += 1;
        continue;
      }

      if (line.startsWith("```")) {
        const language = line.slice(3).trim();
        i += 1;
        const codeLines = [];
        while (i < lines.length && !lines[i].startsWith("```")) {
          codeLines.push(lines[i]);
          i += 1;
        }
        container.append(buildCodeBlock(doc, language, codeLines.join("\n")));
        i += i < lines.length ? 1 : 0;
        continue;
      }

      const heading = line.match(/^(#{1,6})\s+(.+)$/);
      if (heading) {
        const element = doc.createElement(`h${heading[1].length}`);
        appendInline(element, heading[2]);
        container.append(element);
        i += 1;
        continue;
      }

      if (/^([-*_])(?:\s*\1){2,}$/.test(line.trim())) {
        container.append(doc.createElement("hr"));
        i += 1;
        continue;
      }

      if (isTableStart(lines, i)) {
        const header = splitRow(lines[i]);
        const aligns = splitRow(lines[i + 1]).map((cell) => {
          const left = cell.startsWith(":");
          const right = cell.endsWith(":");
          return left && right ? "center" : right ? "right" : left ? "left" : "";
        });
        i += 2;
        const scroller = doc.createElement("div");
        scroller.className = "md-table";
        const table = doc.createElement("table");
        const thead = doc.createElement("thead");
        const headRow = doc.createElement("tr");
        header.forEach((cell, index) => {
          const th = doc.createElement("th");
          if (aligns[index]) th.style.textAlign = aligns[index];
          appendInline(th, cell);
          headRow.append(th);
        });
        thead.append(headRow);
        const tbody = doc.createElement("tbody");
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          const row = doc.createElement("tr");
          const cells = splitRow(lines[i]);
          header.forEach((_, index) => {
            const td = doc.createElement("td");
            if (aligns[index]) td.style.textAlign = aligns[index];
            appendInline(td, cells[index] || "");
            row.append(td);
          });
          tbody.append(row);
          i += 1;
        }
        table.append(thead, tbody);
        scroller.append(table);
        container.append(scroller);
        continue;
      }

      if (line.startsWith("> ")) {
        const quote = doc.createElement("blockquote");
        while (i < lines.length && lines[i].startsWith("> ")) {
          appendInline(quote, lines[i].slice(2));
          quote.append(doc.createElement("br"));
          i += 1;
        }
        container.append(quote);
        continue;
      }

      const unordered = line.match(/^\s*[-*+]\s+(.+)$/);
      const ordered = line.match(/^\s*(\d+)\.\s+(.+)$/);
      if (unordered || ordered) {
        const list = doc.createElement(ordered ? "ol" : "ul");
        if (ordered && Number(ordered[1]) > 1) list.start = Number(ordered[1]);
        while (i < lines.length) {
          const itemMatch = lines[i].match(
            ordered ? /^\s*\d+\.\s+(.+)$/ : /^\s*[-*+]\s+(.+)$/
          );
          if (!itemMatch) break;
          const item = doc.createElement("li");
          appendInline(item, itemMatch[1]);
          list.append(item);
          i += 1;
        }
        container.append(list);
        continue;
      }

      const paragraph = doc.createElement("p");
      appendInline(paragraph, line);
      i += 1;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^#{1,6}\s/.test(lines[i]) &&
        !lines[i].startsWith("```") &&
        !lines[i].startsWith("> ") &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i]) &&
        !isTableStart(lines, i)
      ) {
        paragraph.append(doc.createElement("br"));
        appendInline(paragraph, lines[i]);
        i += 1;
      }
      container.append(paragraph);
    }
  }

  return { renderMarkdown, appendInline };
});
