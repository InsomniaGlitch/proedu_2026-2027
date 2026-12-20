document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("#review-decision-form");
  const message = document.querySelector("#review-message");
  const buttons = form.querySelectorAll('button[type="submit"]');

  initVerdictPanel();

  /* ---------- Панель вердиктов Reviewer ---------- */
  function initVerdictPanel() {
    const utils = window.ReviewUtils;
    const cards = Array.from(document.querySelectorAll(".verdict-card"));
    if (!utils || !cards.length) return;

    const chips = document.querySelectorAll(".filter-chip");
    const emptyNote = document.querySelector("#filter-empty");
    const documentPre = document.querySelector("#document-pre");
    const documentScroll = document.querySelector("#document-scroll");
    const commentField = document.querySelector("#review-comment");

    // Фильтр: все / требуют внимания / выполнено
    function applyFilter(filter) {
      let visible = 0;
      cards.forEach((card) => {
        const show = utils.matchesFilter(filter, card.dataset.verdictClass);
        card.hidden = !show;
        if (show) visible += 1;
      });
      chips.forEach((chip) => chip.classList.toggle("is-active", chip.dataset.filter === filter));
      emptyNote.hidden = visible !== 0;
    }
    chips.forEach((chip) => chip.addEventListener("click", () => applyFilter(chip.dataset.filter)));

    // Развернуть / свернуть все
    document.querySelector("#expand-all").addEventListener("click", () => {
      cards.forEach((card) => { card.open = true; });
    });
    document.querySelector("#collapse-all").addEventListener("click", () => {
      cards.forEach((card) => { card.open = false; });
    });

    // Ссылки «Требуют внимания» открывают нужную карточку
    document.querySelectorAll("[data-jump]").forEach((link) => {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        applyFilter("all");
        const card = document.querySelector(`#verdict-${link.dataset.jump}`);
        if (!card) return;
        card.open = true;
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        card.classList.add("is-flash");
        window.setTimeout(() => card.classList.remove("is-flash"), 1400);
      });
    });

    // «Показать в тексте»: подсветка цитаты в документе
    const originalText = documentPre ? documentPre.textContent : "";

    function clearHighlight() {
      if (documentPre) documentPre.textContent = originalText;
    }

    function highlight(range) {
      clearHighlight();
      const mark = document.createElement("mark");
      mark.className = "evidence-mark";
      mark.textContent = originalText.slice(range.start, range.end);
      documentPre.replaceChildren(
        document.createTextNode(originalText.slice(0, range.start)),
        mark,
        document.createTextNode(originalText.slice(range.end))
      );
      const top = mark.offsetTop - documentScroll.clientHeight / 3;
      documentScroll.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    }

    document.querySelectorAll(".locate-btn").forEach((button) => {
      button.addEventListener("click", () => {
        const range = documentPre
          ? utils.findFragmentRange(originalText, button.dataset.evidence)
          : null;
        if (!range) {
          button.textContent = "Не удалось найти в тексте";
          button.disabled = true;
          return;
        }
        highlight(range);
      });
    });

    // Рекомендации ИИ → в поле комментария (без затирания написанного)
    const insertButton = document.querySelector("#insert-recommendations");
    if (insertButton && commentField) {
      insertButton.addEventListener("click", () => {
        const items = cards
          .filter((card) => card.dataset.verdictClass !== "ok")
          .map((card) => ({
            title: card.dataset.title,
            recommendation: card.dataset.recommendation,
          }));
        commentField.value = utils.appendDraft(commentField.value, utils.buildCommentDraft(items));
        commentField.focus();
      });
    }
  }

  /* ---------- Отправка решения преподавателя ---------- */
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    message.textContent = "";
    message.classList.remove("error");

    const decision = event.submitter?.dataset.decision;
    if (!decision) {
      message.textContent = "Выберите решение.";
      message.classList.add("error");
      return;
    }

    buttons.forEach((button) => {
      button.disabled = true;
    });

    try {
      const response = await fetch(
        `/api/submissions/${form.dataset.submissionId}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            decision,
            comment: form.elements.comment.value,
          }),
        }
      );
      const data = await response.json();
      if (!response.ok || data.status !== "ok") {
        throw new Error(data.message || "Не удалось сохранить решение.");
      }

      window.location.href = "/teacher/queue";
    } catch (error) {
      console.error("teacher_review.js: ошибка сохранения:", error);
      message.textContent = error.message || "Не удалось связаться с сервером.";
      message.classList.add("error");
      buttons.forEach((button) => {
        button.disabled = false;
      });
    }
  });
});
