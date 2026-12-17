/*
 * Чат с Tutor: несколько чатов, повтор/редактирование/остановка запроса,
 * источники со ссылками на учебник. Данные хранятся в PostgreSQL
 * (API: /api/chats, /api/chat), страница отдаёт стартовое состояние в
 * <script id="chat-bootstrap">.
 */
(function () {
  "use strict";

  const utils = window.ChatUtils;
  const markdown = window.ChatMarkdown;
  const FOLLOW_UP_TEXT = "Расскажи подробнее";
  const COLLAPSED_STORAGE_KEY = "proedu.chat.listCollapsed";
  const STATUS_POLL_MS = 30000;

  function init() {
    const byId = (id) => document.getElementById(id);
    const els = {
      layout: byId("chat-layout"),
      list: byId("chat-list"),
      newChat: byId("chat-new"),
      listToggle: byId("chat-list-toggle"),
      listCollapse: byId("chat-list-collapse"),
      listExpand: byId("chat-list-expand"),
      backdrop: byId("chat-backdrop"),
      title: byId("chat-title"),
      messages: byId("chat-messages"),
      jump: byId("chat-jump"),
      form: byId("chat-form"),
      input: byId("chat-input"),
      submit: byId("chat-submit"),
      stop: byId("chat-stop"),
      counter: byId("chat-counter"),
      status: byId("chat-status"),
      badge: byId("chat-service-badge"),
      badgeLabel: byId("chat-service-label"),
      notice: byId("chat-service-notice"),
      confirm: byId("chat-confirm"),
      confirmText: byId("chat-confirm-text"),
      confirmTitle: byId("chat-confirm-title"),
      confirmOk: byId("chat-confirm-ok"),
      confirmCancel: byId("chat-confirm-cancel"),
      toast: byId("chat-toast"),
    };

    let boot = { chats: [], activeChatId: null, messages: [], error: null };
    try {
      boot = JSON.parse(byId("chat-bootstrap").textContent);
    } catch (error) {
      console.error("chat.js: не удалось прочитать стартовые данные:", error);
    }
    const MAX_LENGTH = boot.maxLength || utils.MAX_MESSAGE_LENGTH;

    // ------------------------------------------------------------------
    // Состояние
    // ------------------------------------------------------------------
    const state = {
      chats: boot.chats || [],
      activeId: boot.activeChatId,
      messages: new Map(), // chatId -> [message]
      pending: new Map(), // chatId -> { controller, key }
      drafts: new Map(), // chatId -> текст черновика
      expanded: new Set(), // ключи развёрнутых длинных ответов
      editingKey: null,
      renamingId: null,
      loadingId: null,
      loadError: null,
      limitShown: false,
      service: "checking",
      stick: true,
      keySeq: 0,
    };

    function nextKey() {
      state.keySeq += 1;
      return `m${state.keySeq}`;
    }

    function fromServer(item) {
      return {
        key: nextKey(),
        id: item.id,
        sender: item.sender === "user" ? "user" : "bot",
        text: item.text,
        createdAt: item.created_at,
        status: item.sender === "user" ? "sent" : undefined,
        error: null,
      };
    }

    // Последний вопрос без ответа (например, Langflow был недоступен): даём «Повторить».
    function markUnanswered(list) {
      const last = list[list.length - 1];
      if (last && last.sender === "user") {
        last.status = "error";
        last.error = {
          title: "Ответ не получен",
          hint: "Нажмите «Повторить», чтобы отправить вопрос снова.",
          retryable: true,
        };
      }
      return list;
    }

    function loadList(serverMessages) {
      return markUnanswered((serverMessages || []).map(fromServer));
    }

    if (state.activeId !== null && state.activeId !== undefined) {
      state.messages.set(state.activeId, loadList(boot.messages));
    }
    if (boot.error) state.loadError = boot.error;

    const activeChat = () => state.chats.find((chat) => chat.id === state.activeId) || null;
    const activeMessages = () => state.messages.get(state.activeId) || [];
    const isBusy = () => state.pending.has(state.activeId);

    // ------------------------------------------------------------------
    // Мелкие помощники
    // ------------------------------------------------------------------
    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    function button(label, className, onClick, attrs) {
      const node = el("button", className, label);
      node.type = "button";
      if (attrs) Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, value));
      node.addEventListener("click", onClick);
      return node;
    }

    let toastTimer = null;
    function showToast(text, kind) {
      els.toast.textContent = text;
      els.toast.className = `chat-toast${kind === "error" ? " is-error" : ""}`;
      els.toast.hidden = false;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => {
        els.toast.hidden = true;
      }, 3500);
    }

    function setStatus(text, isError) {
      els.status.textContent = text || "";
      els.status.classList.toggle("error", Boolean(text) && isError !== false);
    }

    async function api(method, url, body, signal) {
      let response;
      try {
        response = await fetch(url, {
          method,
          headers: body === undefined ? {} : { "Content-Type": "application/json" },
          body: body === undefined ? undefined : JSON.stringify(body),
          signal,
        });
      } catch (error) {
        if (error && error.name === "AbortError") throw error;
        const failure = new Error("network");
        failure.status = 0;
        throw failure;
      }
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (!response.ok) {
        const failure = new Error((data && (data.message || data.detail)) || "request failed");
        failure.status = response.status;
        failure.data = data || {};
        throw failure;
      }
      return data;
    }

    // ------------------------------------------------------------------
    // Рендер: сообщения
    // ------------------------------------------------------------------
    function buildSources(parsed) {
      if (!parsed.sourceItems.length && !parsed.citation) return null;
      const footer = el("div", "chat-sources");
      footer.append(el("span", "chat-sources-label", parsed.sourcesTitle));

      if (parsed.citation) {
        const citation = el("div", "chat-citation");
        citation.append(document.createTextNode("Ответ составлен на основе учебного пособия: "));
        if (parsed.citation.url) {
          const link = el("a", "chat-citation-link", parsed.citation.text);
          link.href = parsed.citation.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          citation.append(link);
        } else {
          citation.append(document.createTextNode(parsed.citation.text));
        }
        footer.append(citation);
      }

      if (parsed.sourceItems.length) {
        const chips = el("div", "chat-source-list");
        parsed.sourceItems.forEach((item) => {
          const chip = item.url ? el("a", "chat-source-chip is-link") : el("span", "chat-source-chip");
          if (item.url) {
            chip.href = item.url;
            chip.target = "_blank";
            chip.rel = "noopener noreferrer";
            chip.title = "Открыть учебник на нужной странице";
          }
          chip.append(el("span", "chat-source-name", item.text));
          if (item.note) chip.append(el("span", "chat-source-note", item.note));
          chips.append(chip);
        });
        footer.append(chips);
      }
      return footer;
    }

    // Ответ Tutor: основной текст + (при необходимости) «Показать полностью» и источники.
    function buildBotContent(bubble, msg) {
      const parsed = utils.parseAnswer(msg.text);
      const content = el("div", "bot-content");
      markdown.renderMarkdown(content, parsed.body || msg.text);
      bubble.append(content);

      if (utils.shouldCollapse(parsed.body)) {
        const collapsedLabel = `Показать полностью · ≈ ${utils.readingSeconds(parsed.body)} сек`;
        const expanded = state.expanded.has(msg.key);
        content.classList.toggle("is-collapsed", !expanded);
        const toggle = button(expanded ? "Свернуть" : collapsedLabel, "chat-toggle", () => {
          const collapsed = content.classList.toggle("is-collapsed");
          toggle.textContent = collapsed ? collapsedLabel : "Свернуть";
          toggle.setAttribute("aria-expanded", String(!collapsed));
          if (collapsed) state.expanded.delete(msg.key);
          else state.expanded.add(msg.key);
        });
        toggle.setAttribute("aria-expanded", String(expanded));
        bubble.append(toggle);
      }

      const sources = buildSources(parsed);
      if (sources) bubble.append(sources);
    }

    function buildEditor(msg) {
      const box = el("div", "chat-editor");
      const area = el("textarea");
      area.rows = 1;
      area.value = msg.text;
      area.maxLength = MAX_LENGTH;
      area.setAttribute("aria-label", "Редактирование сообщения");
      const grow = () => {
        area.style.height = "auto";
        area.style.height = `${Math.min(area.scrollHeight, 240)}px`;
      };
      const save = () => {
        const text = area.value.trim();
        if (!text || text === msg.text.trim()) return;
        commitEdit(msg, text);
      };
      area.addEventListener("input", grow);
      area.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          state.editingKey = null;
          renderMessages();
        } else if (utils.enterAction(event) === "send") {
          event.preventDefault();
          save();
        }
      });
      const actions = el("div", "chat-editor-actions");
      actions.append(
        button("Отмена", "chat-link-btn", () => {
          state.editingKey = null;
          renderMessages();
        }),
        button("Отправить", "chat-link-btn is-primary", save)
      );
      box.append(area, actions);
      setTimeout(() => {
        area.focus();
        area.setSelectionRange(area.value.length, area.value.length);
        grow();
      }, 0);
      return box;
    }

    function buildMeta(msg, flags) {
      const meta = el("div", "chat-meta");
      if (msg.createdAt) {
        const time = el("time", "chat-time", utils.formatTime(msg.createdAt));
        time.dateTime = new Date(msg.createdAt).toISOString();
        meta.append(time);
      }
      if (msg.sender === "user") {
        const labels = { sending: "Отправляется…", sent: "Доставлено", error: "Не отправлено" };
        if (labels[msg.status]) {
          meta.append(el("span", `chat-state is-${msg.status}`, labels[msg.status]));
        }
      }

      const actions = el("div", "chat-actions");
      if (msg.sender === "bot") {
        const copy = button("Копировать", "chat-link-btn", () => copyMessage(msg, copy), {
          title: "Скопировать ответ",
        });
        actions.append(copy);
        if (flags.canRegenerate) {
          actions.append(
            button("Заново", "chat-link-btn", () => regenerate(msg), {
              title: "Сгенерировать ответ заново",
            })
          );
        }
      } else if (flags.canEdit) {
        actions.append(
          button("Изменить", "chat-link-btn", () => {
            state.editingKey = msg.key;
            renderMessages();
          }, { title: "Изменить сообщение и отправить заново" })
        );
      }
      if (actions.childNodes.length) meta.append(actions);
      return meta;
    }

    function buildError(msg) {
      const error = msg.error || utils.describeError(500, "");
      const box = el("div", "chat-error");
      box.setAttribute("role", "alert");
      box.append(el("strong", "chat-error-title", error.title));
      if (error.hint) box.append(el("span", "chat-error-hint", error.hint));
      if (error.retryable && !isBusy()) {
        box.append(button("Повторить", "chat-link-btn is-primary", () => retry(msg)));
      }
      return box;
    }

    function buildItem(msg, flags) {
      const item = el("div", `chat-item ${msg.sender}-item`);
      item.dataset.key = msg.key;
      if (msg.id) item.dataset.id = String(msg.id);

      if (msg.sender === "user" && state.editingKey === msg.key) {
        item.append(buildEditor(msg));
        return item;
      }

      const bubble = el("div", `chat-message ${msg.sender}-message`);
      if (msg.sender === "bot") {
        buildBotContent(bubble, msg);
      } else {
        const content = el("div");
        content.append(el("p", "chat-user-text", msg.text));
        bubble.append(content);
      }
      item.append(bubble, buildMeta(msg, flags));
      if (msg.sender === "user" && msg.status === "error") item.append(buildError(msg));
      return item;
    }

    function buildGreeting() {
      const item = el("div", "chat-item bot-item");
      const bubble = el("div", "chat-message bot-message greeting");
      const content = el("div");
      markdown.renderMarkdown(content, utils.GREETING);
      bubble.append(content);
      item.append(bubble);

      const suggestions = el("div", "chat-suggestions");
      suggestions.setAttribute("aria-label", "Примеры вопросов");
      utils.SUGGESTIONS.forEach((text) => {
        suggestions.append(
          button(text, "chat-chip chat-suggestion", () => {
            if (!isBusy()) sendNew(text);
          })
        );
      });
      item.append(suggestions);
      return item;
    }

    function buildTyping() {
      const bubble = el("div", "chat-message bot-message chat-typing");
      bubble.setAttribute("aria-label", "Tutor печатает");
      bubble.innerHTML = "<span></span><span></span><span></span>";
      return bubble;
    }

    function renderMessages() {
      const container = els.messages;
      const previousTop = container.scrollTop;
      container.replaceChildren();

      if (state.activeId === null || state.activeId === undefined) {
        container.append(
          el("div", "chat-placeholder is-error", state.loadError || "Чат недоступен.")
        );
        syncComposer();
        return;
      }
      if (state.loadingId === state.activeId) {
        container.append(el("div", "chat-placeholder", "Загружаем переписку…"));
        syncComposer();
        return;
      }
      if (state.loadError && !state.messages.has(state.activeId)) {
        const box = el("div", "chat-placeholder is-error", state.loadError);
        box.append(button("Повторить", "chat-link-btn is-primary", () => openChat(state.activeId, true)));
        container.append(box);
        syncComposer();
        return;
      }

      const list = activeMessages();
      const busy = isBusy();
      if (!list.length) container.append(buildGreeting());

      const lastIndex = list.length - 1;
      list.forEach((msg, index) => {
        container.append(
          buildItem(msg, {
            canEdit: !busy && msg.id !== null,
            canRegenerate: !busy && index === lastIndex && msg.sender === "bot",
          })
        );
      });

      if (busy) container.append(buildTyping());
      renderFollowUp(list, busy);

      if (state.stick || (list.length && list[list.length - 1].sender === "user")) {
        container.scrollTop = container.scrollHeight;
      } else {
        container.scrollTop = previousTop;
      }
      updateJump();
      syncComposer();
    }

    // Быстрый запрос «Подробнее» — только под последним ответом Tutor.
    function renderFollowUp(list, busy) {
      const last = list[list.length - 1];
      if (busy || !last || last.sender !== "bot") return;
      const row = el("div", "chat-followups");
      const chip = button("Подробнее", "chat-chip", () => sendNew(FOLLOW_UP_TEXT), {
        title: "Попросить Tutor раскрыть ответ подробнее",
      });
      row.append(chip);
      els.messages.append(row);
    }

    function updateJump() {
      const distance =
        els.messages.scrollHeight - els.messages.scrollTop - els.messages.clientHeight;
      state.stick = distance < 120;
      els.jump.hidden = !(distance > 240);
    }

    // ------------------------------------------------------------------
    // Рендер: список чатов
    // ------------------------------------------------------------------
    function sortChats() {
      state.chats.sort((a, b) => {
        const diff = new Date(b.updated_at || 0) - new Date(a.updated_at || 0);
        return diff || b.id - a.id;
      });
    }

    function buildRenameRow(chat) {
      const row = el("li", "chat-list-item is-editing");
      const form = el("form", "chat-rename-form");
      const input = el("input", "chat-rename-input");
      input.type = "text";
      input.value = chat.title;
      input.maxLength = utils.MAX_TITLE_LENGTH;
      input.placeholder = "Название чата";
      input.setAttribute("aria-label", "Название чата");
      const cancel = () => {
        state.renamingId = null;
        renderChatList();
      };
      form.addEventListener("keydown", (event) => {
        if (event.key === "Escape") cancel();
      });
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const title = utils.normalizeTitle(input.value);
        state.renamingId = null;
        if (title && title !== chat.title) renameChat(chat, title);
        else renderChatList();
      });
      const save = el("button", "chat-icon-btn", "✓");
      save.type = "submit";
      save.title = "Сохранить (Enter)";
      save.setAttribute("aria-label", "Сохранить");
      const cancelBtn = button("✕", "chat-icon-btn", cancel, {
        title: "Отмена (Esc)",
        "aria-label": "Отмена",
      });
      form.append(input, save, cancelBtn);
      row.append(form);
      setTimeout(() => {
        input.focus({ preventScroll: true });
        input.select();
      }, 0);
      return row;
    }

    function renderChatList() {
      sortChats();
      els.list.replaceChildren();
      state.chats.forEach((chat) => {
        if (state.renamingId === chat.id) {
          els.list.append(buildRenameRow(chat));
          return;
        }
        const active = chat.id === state.activeId;
        const row = el("li", `chat-list-item${active ? " is-active" : ""}`);
        row.dataset.chatId = String(chat.id);

        const select = el("button", "chat-list-select");
        select.type = "button";
        if (active) select.setAttribute("aria-current", "true");
        select.addEventListener("click", () => openChat(chat.id));

        const icon = el("span", state.pending.has(chat.id) ? "chat-list-icon is-pending" : "chat-list-icon");
        if (state.pending.has(chat.id)) {
          icon.setAttribute("role", "img");
          icon.setAttribute("aria-label", "Идёт ответ");
        } else {
          icon.textContent = "💬";
          icon.setAttribute("aria-hidden", "true");
        }
        const text = el("span", "chat-list-text");
        text.append(
          el("span", "chat-list-title", chat.title),
          el("span", "chat-list-day", utils.formatDay(chat.updated_at))
        );
        select.append(icon, text);

        const actions = el("div", "chat-list-actions");
        actions.append(
          button("✎", "chat-icon-btn", () => {
            state.renamingId = chat.id;
            renderChatList();
          }, { "aria-label": `Переименовать чат «${chat.title}»`, title: "Переименовать" }),
          button("🗑", "chat-icon-btn", () => requestDelete(chat), {
            "aria-label": `Удалить чат «${chat.title}»`,
            title: "Удалить",
          })
        );
        row.append(select, actions);
        els.list.append(row);
      });
    }

    function renderHeader() {
      const chat = activeChat();
      els.title.textContent = chat ? chat.title : utils.DEFAULT_CHAT_TITLE;
    }

    function renderAll() {
      renderChatList();
      renderHeader();
      renderMessages();
    }

    // ------------------------------------------------------------------
    // Поле ввода
    // ------------------------------------------------------------------
    function autosize() {
      els.input.style.height = "auto";
      els.input.style.height = `${Math.min(els.input.scrollHeight, 180)}px`;
    }

    function syncComposer() {
      const busy = isBusy();
      const length = els.input.value.length;
      const tooLong = length > MAX_LENGTH;
      const hasChat = state.activeId !== null && state.activeId !== undefined;
      els.submit.hidden = busy;
      els.stop.hidden = !busy;
      els.submit.disabled =
        busy || !hasChat || tooLong || !els.input.value.trim() || state.loadingId === state.activeId;
      els.input.disabled = !hasChat;
      els.counter.textContent = utils.shouldShowCounter(length, MAX_LENGTH)
        ? `${length}/${MAX_LENGTH}`
        : "";
      els.counter.classList.toggle("is-over", tooLong);
      els.input.classList.toggle("is-over", tooLong);
      if (tooLong && !state.limitShown) {
        state.limitShown = true;
        setStatus(`Сообщение слишком длинное — сократите его до ${MAX_LENGTH} символов.`, true);
      } else if (!tooLong && state.limitShown) {
        state.limitShown = false;
        setStatus("");
      }
    }

    function focusComposer() {
      setTimeout(() => {
        if (!els.input.disabled) els.input.focus({ preventScroll: true });
      }, 30);
    }

    // ------------------------------------------------------------------
    // Отправка
    // ------------------------------------------------------------------
    function touchChat(chatId, patch) {
      const chat = state.chats.find((item) => item.id === chatId);
      if (chat) Object.assign(chat, patch);
    }

    function sendNew(text) {
      const chatId = state.activeId;
      if (chatId === null || chatId === undefined || state.pending.has(chatId)) return;
      const list = state.messages.get(chatId) || [];
      state.messages.set(chatId, list);
      const msg = {
        key: nextKey(),
        id: null,
        sender: "user",
        text,
        createdAt: new Date().toISOString(),
        status: "sending",
        error: null,
      };
      list.push(msg);
      state.stick = true;
      touchChat(chatId, { updated_at: new Date().toISOString() });
      runRequest(chatId, msg, null);
    }

    async function runRequest(chatId, msg, replaceFrom) {
      const controller = new AbortController();
      state.pending.set(chatId, { controller, key: msg.key });
      msg.status = "sending";
      msg.error = null;
      setStatus("");
      renderAll();

      try {
        const data = await api(
          "POST",
          "/api/chat",
          { message: msg.text, chat_id: chatId, replace_from: replaceFrom },
          controller.signal
        );
        msg.id = data.user_message.id;
        msg.createdAt = data.user_message.created_at;
        msg.status = "sent";
        msg.error = null;
        const list = state.messages.get(chatId);
        if (list) list.push(fromServer(data.bot_message));
        if (data.chat) {
          const index = state.chats.findIndex((item) => item.id === chatId);
          if (index !== -1) state.chats[index] = data.chat;
        }
        if (chatId !== state.activeId) {
          const chat = state.chats.find((item) => item.id === chatId);
          showToast(`Tutor ответил в чате «${chat ? chat.title : "Чат"}»`);
        }
      } catch (error) {
        if (!(error && error.name === "AbortError")) console.warn("chat.js: ошибка чата:", error.message);
        await handleFailure(chatId, msg, error);
      } finally {
        state.pending.delete(chatId);
        renderAll();
        if (chatId === state.activeId) focusComposer();
      }
    }

    async function handleFailure(chatId, msg, error) {
      const data = error.data || {};
      if (error.status === 401) {
        msg.status = "error";
        msg.error = utils.describeError(401, "");
        setTimeout(() => {
          window.location.href = "/login";
        }, 1500);
        return;
      }
      // Сервер сохранил вопрос и сообщил его id (Langflow недоступен и т. п.).
      if (data.message_id) {
        msg.id = data.message_id;
        msg.status = "error";
        msg.error = utils.describeError(error.status, error.message);
        return;
      }
      // Ошибка до сохранения вопроса (валидация, чат удалён, БД).
      if (error.status && error.status !== 0) {
        msg.status = "error";
        msg.error = utils.describeError(error.status, error.message);
        if (error.status === 404) refreshChats();
        return;
      }
      // «Остановить» или обрыв сети: вопрос мог успеть сохраниться — сверяемся с сервером.
      const lostStatus = error.name === "AbortError" ? 499 : 0;
      await reconcile(chatId, msg, lostStatus);
    }

    // Сверяет локальный вопрос с тем, что реально лежит в БД.
    async function reconcile(chatId, msg, lostStatus) {
      let data;
      try {
        data = await api("GET", `/api/chats/${chatId}`);
      } catch (error) {
        msg.status = "error";
        msg.error = utils.describeError(lostStatus, "");
        return;
      }
      const server = loadList(data.messages);
      const mirrored = server[server.length - 1];
      const answered =
        server.length >= 2 &&
        server[server.length - 1].sender === "bot" &&
        server[server.length - 2].sender === "user" &&
        server[server.length - 2].text === msg.text;
      if (answered) {
        state.messages.set(chatId, markUnanswered(server));
        if (data.chat) touchChat(chatId, data.chat);
        return;
      }
      if (mirrored && mirrored.sender === "user" && mirrored.text === msg.text) {
        mirrored.error = utils.describeError(lostStatus, "");
        state.messages.set(chatId, server);
        if (data.chat) touchChat(chatId, data.chat);
        return;
      }
      // Вопрос на сервер не попал: убираем его и возвращаем текст в поле ввода.
      state.messages.set(chatId, server);
      if (!state.drafts.get(chatId) && !(chatId === state.activeId && els.input.value)) {
        if (chatId === state.activeId) {
          els.input.value = msg.text;
          autosize();
        } else {
          state.drafts.set(chatId, msg.text);
        }
      }
      setStatus(utils.describeError(lostStatus, "").title, true);
    }

    // id вопроса на сервере (если локальный ещё не синхронизирован).
    async function resolveServerId(chatId, msg) {
      if (msg.id) return msg.id;
      try {
        const data = await api("GET", `/api/chats/${chatId}`);
        const server = data.messages;
        const last = server[server.length - 1];
        if (last && last.sender === "user" && last.text === msg.text) return last.id;
      } catch (error) {
        /* нет связи — отправим как новое */
      }
      return null;
    }

    async function retry(msg) {
      const chatId = state.activeId;
      if (isBusy()) return;
      const replaceFrom = await resolveServerId(chatId, msg);
      const list = state.messages.get(chatId) || [];
      const index = list.indexOf(msg);
      if (index === -1) return;
      list.length = index + 1; // всё после вопроса пересоздастся
      runRequest(chatId, msg, replaceFrom);
    }

    async function commitEdit(msg, text) {
      const chatId = state.activeId;
      if (isBusy()) return;
      state.editingKey = null;
      const replaceFrom = await resolveServerId(chatId, msg);
      const list = state.messages.get(chatId) || [];
      const index = list.indexOf(msg);
      if (index === -1) return;
      list.length = index + 1;
      msg.text = text;
      state.stick = true;
      runRequest(chatId, msg, replaceFrom);
    }

    async function regenerate(botMsg) {
      const chatId = state.activeId;
      if (isBusy()) return;
      const list = state.messages.get(chatId) || [];
      const index = list.indexOf(botMsg);
      if (index === -1) return;
      let userIndex = index - 1;
      while (userIndex >= 0 && list[userIndex].sender !== "user") userIndex -= 1;
      if (userIndex < 0) return;
      const userMsg = list[userIndex];
      const replaceFrom = await resolveServerId(chatId, userMsg);
      list.length = userIndex + 1;
      state.stick = true;
      runRequest(chatId, userMsg, replaceFrom);
    }

    async function copyMessage(msg, trigger) {
      try {
        await navigator.clipboard.writeText(msg.text);
        trigger.textContent = "Скопировано";
        setTimeout(() => {
          trigger.textContent = "Копировать";
        }, 1800);
      } catch (error) {
        showToast("Не удалось скопировать — буфер обмена недоступен", "error");
      }
    }

    function stopRequest() {
      const pending = state.pending.get(state.activeId);
      if (pending) pending.controller.abort();
    }

    // ------------------------------------------------------------------
    // Чаты: открыть / создать / переименовать / удалить
    // ------------------------------------------------------------------
    function setUrl(chatId) {
      try {
        const url = new URL(window.location.href);
        url.searchParams.set("chat", String(chatId));
        window.history.replaceState(null, "", url);
      } catch (error) {
        /* не критично */
      }
    }

    function closeDrawer() {
      document.body.classList.remove("chat-list-open");
      els.backdrop.hidden = true;
      els.listToggle.setAttribute("aria-expanded", "false");
    }

    async function openChat(chatId, force) {
      if (!force && chatId === state.activeId && state.messages.has(chatId)) {
        closeDrawer();
        focusComposer();
        return;
      }
      if (state.activeId !== null && state.activeId !== undefined) {
        state.drafts.set(state.activeId, els.input.value);
      }
      state.activeId = chatId;
      state.editingKey = null;
      state.loadError = null;
      state.stick = true;
      closeDrawer();
      setUrl(chatId);
      els.input.value = state.drafts.get(chatId) || "";
      autosize();
      setStatus("");

      if (state.messages.has(chatId) && !force) {
        renderAll();
        focusComposer();
        return;
      }
      state.loadingId = chatId;
      renderAll();
      try {
        const data = await api("GET", `/api/chats/${chatId}`);
        state.messages.set(chatId, loadList(data.messages));
        touchChat(chatId, data.chat);
      } catch (error) {
        if (error.status === 404) {
          state.chats = state.chats.filter((chat) => chat.id !== chatId);
          state.loadingId = null;
          showToast("Этот чат уже удалён", "error");
          await afterActiveGone();
          return;
        }
        state.loadError = utils.describeError(error.status, error.message).title;
      } finally {
        if (state.loadingId === chatId) state.loadingId = null;
      }
      if (chatId === state.activeId) {
        renderAll();
        focusComposer();
      }
    }

    async function newChat() {
      closeDrawer();
      const current = activeChat();
      if (current && !isBusy() && activeMessages().length === 0 && state.messages.has(current.id)) {
        focusComposer();
        return;
      }
      els.newChat.disabled = true;
      try {
        const data = await api("POST", "/api/chats", {});
        if (!state.chats.some((chat) => chat.id === data.chat.id)) state.chats.unshift(data.chat);
        state.messages.set(data.chat.id, state.messages.get(data.chat.id) || []);
        await openChat(data.chat.id);
      } catch (error) {
        showToast(utils.describeError(error.status, error.message).title, "error");
      } finally {
        els.newChat.disabled = false;
      }
    }

    async function renameChat(chat, title) {
      const previous = chat.title;
      chat.title = title;
      renderChatList();
      renderHeader();
      try {
        const data = await api("PATCH", `/api/chats/${chat.id}`, { title });
        touchChat(chat.id, data.chat);
      } catch (error) {
        chat.title = previous;
        showToast("Не удалось переименовать чат", "error");
      }
      renderChatList();
      renderHeader();
    }

    async function requestDelete(chat) {
      const hasMessages =
        chat.message_count > 0 || (state.messages.get(chat.id) || []).length > 0;
      if (hasMessages) {
        const ok = await confirmDialog(
          "Удалить чат?",
          `Чат «${chat.title}» и вся его переписка будут удалены без возможности восстановления.`,
          "Удалить"
        );
        if (!ok) return;
      }
      const pending = state.pending.get(chat.id);
      if (pending) pending.controller.abort();
      try {
        await api("DELETE", `/api/chats/${chat.id}`);
      } catch (error) {
        if (error.status !== 404) {
          showToast("Не удалось удалить чат", "error");
          return;
        }
      }
      state.chats = state.chats.filter((item) => item.id !== chat.id);
      state.messages.delete(chat.id);
      state.drafts.delete(chat.id);
      showToast("Чат удалён");
      if (chat.id === state.activeId) {
        state.activeId = null;
        await afterActiveGone();
      } else {
        renderChatList();
      }
    }

    // Открытый чат исчез: переходим к самому свежему или создаём новый.
    async function afterActiveGone() {
      sortChats();
      if (state.chats.length) {
        state.activeId = null;
        await openChat(state.chats[0].id, !state.messages.has(state.chats[0].id));
        return;
      }
      try {
        const data = await api("POST", "/api/chats", {});
        state.chats = [data.chat];
        state.messages.set(data.chat.id, []);
        await openChat(data.chat.id);
      } catch (error) {
        state.activeId = null;
        state.loadError = "Не удалось создать чат.";
        renderAll();
      }
    }

    async function refreshChats() {
      try {
        const data = await api("GET", "/api/chats");
        state.chats = data.chats;
        if (!state.chats.some((chat) => chat.id === state.activeId)) {
          state.activeId = null;
          await afterActiveGone();
        } else {
          renderChatList();
          renderHeader();
        }
      } catch (error) {
        /* список обновится при следующем действии */
      }
    }

    // ------------------------------------------------------------------
    // Подтверждение удаления
    // ------------------------------------------------------------------
    function confirmDialog(title, text, okLabel) {
      return new Promise((resolve) => {
        const previousFocus = document.activeElement;
        els.confirmTitle.textContent = title;
        els.confirmText.textContent = text;
        els.confirmOk.textContent = okLabel;
        els.confirm.hidden = false;
        els.confirmCancel.focus();

        const finish = (result) => {
          els.confirm.hidden = true;
          els.confirm.removeEventListener("keydown", onKey);
          els.confirm.removeEventListener("click", onBackdrop);
          els.confirmOk.removeEventListener("click", onOk);
          els.confirmCancel.removeEventListener("click", onCancel);
          if (previousFocus && previousFocus.focus) previousFocus.focus();
          resolve(result);
        };
        const onOk = () => finish(true);
        const onCancel = () => finish(false);
        const onBackdrop = (event) => {
          if (event.target === els.confirm) finish(false);
        };
        const onKey = (event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            finish(false);
          } else if (event.key === "Tab") {
            const order = [els.confirmCancel, els.confirmOk];
            const index = order.indexOf(document.activeElement);
            event.preventDefault();
            order[(index + (event.shiftKey ? order.length - 1 : 1)) % order.length].focus();
          }
        };
        els.confirmOk.addEventListener("click", onOk);
        els.confirmCancel.addEventListener("click", onCancel);
        els.confirm.addEventListener("click", onBackdrop);
        els.confirm.addEventListener("keydown", onKey);
      });
    }

    // ------------------------------------------------------------------
    // Состояние сервиса Tutor
    // ------------------------------------------------------------------
    function renderService(info) {
      state.service = info.state;
      const badge = utils.serviceBadge(info.state);
      els.badge.className = `chat-badge is-${badge.tone}`;
      els.badgeLabel.textContent = badge.label;

      if (info.state === "not_configured") {
        els.notice.textContent =
          "Tutor ещё не настроен: администратору нужно заполнить " +
          (info.missing && info.missing.length ? info.missing.join(", ") : "параметры Langflow") +
          " в .env.";
        els.notice.hidden = false;
      } else if (info.state === "offline") {
        els.notice.textContent =
          "Нет связи с Tutor (Langflow). Сообщения могут не отправиться — попробуйте позже.";
        els.notice.hidden = false;
      } else {
        els.notice.hidden = true;
      }
    }

    async function refreshStatus() {
      try {
        renderService(await api("GET", "/api/chat/status"));
      } catch (error) {
        if (error.status === 401) return;
        renderService({ state: "offline", missing: [] });
      }
    }

    // ------------------------------------------------------------------
    // События
    // ------------------------------------------------------------------
    els.form.addEventListener("submit", (event) => {
      event.preventDefault();
      const text = els.input.value.trim();
      if (!text) {
        els.input.focus();
        return;
      }
      if (text.length > MAX_LENGTH || isBusy()) return;
      els.input.value = "";
      state.drafts.delete(state.activeId);
      autosize();
      sendNew(text);
    });

    els.input.addEventListener("keydown", (event) => {
      if (utils.enterAction(event) === "send") {
        event.preventDefault();
        els.form.requestSubmit ? els.form.requestSubmit() : els.form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });
    els.input.addEventListener("input", () => {
      autosize();
      syncComposer();
    });

    els.stop.addEventListener("click", stopRequest);
    els.newChat.addEventListener("click", newChat);
    els.jump.addEventListener("click", () => {
      els.messages.scrollTo({ top: els.messages.scrollHeight, behavior: "smooth" });
    });
    els.messages.addEventListener("scroll", updateJump);

    function setListCollapsed(collapsed) {
      els.layout.classList.toggle("is-list-collapsed", collapsed);
      els.listExpand.hidden = !collapsed;
      try {
        window.localStorage.setItem(COLLAPSED_STORAGE_KEY, collapsed ? "1" : "0");
      } catch (error) {
        /* localStorage недоступен */
      }
    }
    els.listCollapse.addEventListener("click", () => setListCollapsed(true));
    els.listExpand.addEventListener("click", () => setListCollapsed(false));
    try {
      if (window.localStorage.getItem(COLLAPSED_STORAGE_KEY) === "1") setListCollapsed(true);
    } catch (error) {
      /* localStorage недоступен */
    }

    els.listToggle.addEventListener("click", () => {
      const open = document.body.classList.toggle("chat-list-open");
      els.backdrop.hidden = !open;
      els.listToggle.setAttribute("aria-expanded", String(open));
    });
    els.backdrop.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && document.body.classList.contains("chat-list-open")) closeDrawer();
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshStatus();
    });
    window.addEventListener("online", refreshStatus);
    window.addEventListener("offline", () => renderService({ state: "offline", missing: [] }));
    setInterval(() => {
      if (!document.hidden) refreshStatus();
    }, STATUS_POLL_MS);

    // ------------------------------------------------------------------
    // Старт
    // ------------------------------------------------------------------
    renderAll();
    refreshStatus();
    if (state.activeId !== null && state.activeId !== undefined) {
      setUrl(state.activeId);
      els.messages.scrollTop = els.messages.scrollHeight;
      focusComposer();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
