document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("#chat-form");
  const input = document.querySelector("#chat-input");
  const messages = document.querySelector("#chat-messages");
  const status = document.querySelector("#chat-status");
  const submitButton = form.querySelector('button[type="submit"]');

  function appendInline(container, text) {
    const pattern = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|~~[^~]+~~|\*[^*]+\*|_[^_]+_|\[[^\]]+\]\((?:https?:\/\/|mailto:)[^)]+\))/g;
    let lastIndex = 0;

    for (const match of text.matchAll(pattern)) {
      if (match.index > lastIndex) {
        container.append(document.createTextNode(text.slice(lastIndex, match.index)));
      }

      const token = match[0];
      if (token.startsWith("`")) {
        const code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        container.append(code);
      } else if (token.startsWith("~~")) {
        const del = document.createElement("del");
        del.textContent = token.slice(2, -2);
        container.append(del);
      } else if (token.startsWith("**") || token.startsWith("__")) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        container.append(strong);
      } else if (token.startsWith("*") || token.startsWith("_")) {
        const em = document.createElement("em");
        em.textContent = token.slice(1, -1);
        container.append(em);
      } else if (token.startsWith("[")) {
        const linkMatch = token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
        if (linkMatch) {
          const link = document.createElement("a");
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
      container.append(document.createTextNode(text.slice(lastIndex)));
    }
  }

  function renderMarkdown(container, markdown) {
    container.replaceChildren();
    const lines = markdown.replace(/\r\n?/g, "\n").split("\n");
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (!line.trim()) {
        i += 1;
        continue;
      }

      if (line.startsWith("```")) {
        const code = document.createElement("pre");
        const block = document.createElement("code");
        i += 1;
        const codeLines = [];
        while (i < lines.length && !lines[i].startsWith("```")) {
          codeLines.push(lines[i]);
          i += 1;
        }
        block.textContent = codeLines.join("\n");
        code.append(block);
        container.append(code);
        i += i < lines.length ? 1 : 0;
        continue;
      }

      const heading = line.match(/^(#{1,6})\s+(.+)$/);
      if (heading) {
        const element = document.createElement(`h${heading[1].length}`);
        appendInline(element, heading[2]);
        container.append(element);
        i += 1;
        continue;
      }

      if (/^([-*_])(?:\s*\1){2,}$/.test(line.trim())) {
        container.append(document.createElement("hr"));
        i += 1;
        continue;
      }

      if (line.startsWith("> ")) {
        const quote = document.createElement("blockquote");
        while (i < lines.length && lines[i].startsWith("> ")) {
          appendInline(quote, lines[i].slice(2));
          quote.append(document.createElement("br"));
          i += 1;
        }
        container.append(quote);
        continue;
      }

      const unordered = line.match(/^\s*[-*+]\s+(.+)$/);
      const ordered = line.match(/^\s*(\d+)\.\s+(.+)$/);
      if (unordered || ordered) {
        const list = document.createElement(ordered ? "ol" : "ul");
        while (i < lines.length) {
          const itemMatch = lines[i].match(ordered ? /^\s*\d+\.\s+(.+)$/ : /^\s*[-*+]\s+(.+)$/);
          if (!itemMatch) break;
          const item = document.createElement("li");
          appendInline(item, itemMatch[1]);
          list.append(item);
          i += 1;
        }
        container.append(list);
        continue;
      }

      const paragraph = document.createElement("p");
      appendInline(paragraph, line);
      i += 1;
      while (i < lines.length && lines[i].trim() && !/^#{1,6}\s/.test(lines[i]) && !lines[i].startsWith("```") && !lines[i].startsWith("> ") && !/^\s*[-*+]\s+/.test(lines[i]) && !/^\s*\d+\.\s+/.test(lines[i])) {
        paragraph.append(document.createElement("br"));
        appendInline(paragraph, lines[i]);
        i += 1;
      }
      container.append(paragraph);
    }
  }

  const utils = window.ChatUtils;
  const FOLLOW_UP_TEXT = "Расскажи подробнее";

  // Ответ Tutor: основной текст + (при необходимости) «Показать полностью» и чипы источников.
  function buildBotContent(bubble, text) {
    const { body, sources } = utils.parseAnswer(text);
    const content = document.createElement("div");
    content.className = "bot-content";
    renderMarkdown(content, body || text);
    bubble.append(content);

    if (utils.shouldCollapse(body)) {
      content.classList.add("is-collapsed");
      const seconds = utils.readingSeconds(body);
      const collapsedLabel = `Показать полностью · ≈ ${seconds} сек`;
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "chat-toggle";
      toggle.textContent = collapsedLabel;
      toggle.setAttribute("aria-expanded", "false");
      toggle.addEventListener("click", () => {
        const collapsed = content.classList.toggle("is-collapsed");
        toggle.textContent = collapsed ? collapsedLabel : "Свернуть";
        toggle.setAttribute("aria-expanded", String(!collapsed));
      });
      bubble.append(toggle);
    }

    if (sources.length) {
      const footer = document.createElement("div");
      footer.className = "chat-sources";
      const label = document.createElement("span");
      label.className = "chat-sources-label";
      label.textContent = "Источники";
      footer.append(label);
      sources.forEach((source) => {
        const chip = document.createElement("span");
        chip.className = "chat-source-chip";
        chip.textContent = source;
        footer.append(chip);
      });
      bubble.append(footer);
    }
  }

  function addMessage(text, sender) {
    const bubble = document.createElement("div");
    bubble.className = `chat-message ${sender}-message`;

    if (sender === "bot") {
      buildBotContent(bubble, text);
    } else {
      const content = document.createElement("div");
      const paragraph = document.createElement("p");
      paragraph.textContent = text;
      content.append(paragraph);
      bubble.append(content);
    }

    messages.append(bubble);
    messages.scrollTop = messages.scrollHeight;
  }

  // Быстрый запрос «Подробнее» — только под последним ответом Tutor.
  function refreshFollowUp() {
    messages.querySelectorAll(".chat-followups").forEach((node) => node.remove());
    const last = messages.lastElementChild;
    if (!last || !last.classList.contains("bot-message") || last.classList.contains("greeting")) {
      return;
    }
    const row = document.createElement("div");
    row.className = "chat-followups";
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chat-chip";
    chip.textContent = "Подробнее";
    chip.title = "Попросить Tutor раскрыть ответ подробнее";
    chip.addEventListener("click", () => sendMessage(FOLLOW_UP_TEXT));
    row.append(chip);
    messages.append(row);
    messages.scrollTop = messages.scrollHeight;
  }

  function showTyping() {
    const bubble = document.createElement("div");
    bubble.className = "chat-message bot-message chat-typing";
    bubble.setAttribute("aria-label", "Tutor печатает");
    bubble.innerHTML = "<span></span><span></span><span></span>";
    messages.append(bubble);
    messages.scrollTop = messages.scrollHeight;
    return bubble;
  }

  // Ответы из истории, загруженные сервером, оформляем так же, как новые.
  document.querySelectorAll(".bot-message").forEach((bubble) => {
    const paragraph = bubble.querySelector("p");
    if (!paragraph) return;
    const text = paragraph.textContent;
    bubble.replaceChildren();
    if (bubble.classList.contains("greeting")) {
      const content = document.createElement("div");
      renderMarkdown(content, text);
      bubble.append(content);
    } else {
      buildBotContent(bubble, text);
    }
  });
  refreshFollowUp();
  messages.scrollTop = messages.scrollHeight;

  async function sendMessage(message) {
    status.textContent = "";
    status.classList.remove("error");
    messages.querySelectorAll(".chat-followups").forEach((node) => node.remove());
    addMessage(message, "user");
    submitButton.disabled = true;
    const typing = showTyping();

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message }),
      });
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || data.detail || "Не удалось получить ответ от чата.");
      }

      typing.remove();
      addMessage(data.response, "bot");
    } catch (error) {
      console.error("chat.js: ошибка чата:", error);
      typing.remove();
      status.textContent = error.message || "Не удалось связаться с сервером.";
      status.classList.add("error");
    } finally {
      submitButton.disabled = false;
      refreshFollowUp();
      input.focus();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) {
      input.focus();
      return;
    }
    input.value = "";
    sendMessage(message);
  });
});
