(() => {
  "use strict";
  if (!document.documentElement.hasAttribute("data-agentoon-desktop")) return;

  class QuestionInbox {
    static refreshInterval = 3000;
    static rowSelector = ".at-row[data-task-id]";
    static descriptionPrefix = "at-question-attention-";
    at = null;
    slug = "";
    generation = 0;
    rows = [];
    drafts = new Map();
    pending = new Set();
    index = 0;
    latest = 0;
    request = null;
    readError = "";
    rendered = "";
    bell = null;
    bellFocused = false;
    sidebar = null;
    markerSerial = 0;
    sidebarObserver = new MutationObserver(records => {
      const rowOrTitle = `${QuestionInbox.rowSelector}, .at-task-title`;
      if (records.some(record => [...record.addedNodes, ...record.removedNodes].some(node => {
        if (node.nodeType !== Node.ELEMENT_NODE) return false;
        return node.matches(rowOrTitle) || node.querySelector(rowOrTitle) ||
          (node.classList.contains("at-question-mark") &&
           record.target.getAttribute("aria-describedby")?.split(/\s+/).includes(node.id) &&
           !record.target.contains(node));
      }))) {
        this.markRows();
      }
    });

    element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    button(text, listener) {
      const button = this.element("button", text);
      button.type = "button";
      button.addEventListener("click", listener);
      return button;
    }

    icon() {
      const icon = this.element("span", "", "codicon codicon-bell");
      icon.setAttribute("aria-hidden", "true");
      return icon;
    }

    sync(at = window.AT) {
      if (!at) return;
      const slug = at.app?.projectSlug ?? at.project ?? "";
      if (this.at !== at || this.slug !== slug) {
        this.at = at;
        this.slug = slug;
        this.generation++;
        this.request?.abort();
        this.request = null;
        this.rows = [];
        this.latest = 0;
        this.readError = "";
        this.index = 0;
        if (this.dialog?.open) this.dialog.close();
      }
      at.questions = this;
      this.mount();
      this.paint();
    }

    mount() {
      const bar = document.getElementById("bottombar");
      if (!bar) return;
      if (!this.bell) this.createControls();
      const anchor = [...bar.querySelectorAll("#at-usage-meters")].at(-1) ||
        bar.querySelector(":scope > #bottombar-stats");
      const parent = anchor?.parentElement ?? bar;
      if (this.bell.parentNode === parent && this.bell.nextSibling === anchor) return;
      const active = document.activeElement;
      const restore = active === this.bell || (active === document.body && this.bellFocused);
      if (this.bell.isConnected && parent.moveBefore) parent.moveBefore(this.bell, anchor);
      else parent.insertBefore(this.bell, anchor);
      if (restore && document.activeElement !== this.bell) this.bell.focus({preventScroll: true});
    }

    createControls() {
      this.bell = this.button("", () => this.open());
      this.bell.id = "at-questions-bell";
      this.bell.setAttribute("aria-haspopup", "dialog");
      this.bell.setAttribute("aria-controls", "at-questions-dialog");
      this.count = this.element("span", "", "at-questions-count");
      this.count.setAttribute("aria-hidden", "true");
      this.bell.append(this.icon(), this.count);
      this.bell.addEventListener("focus", () => { this.bellFocused = true; });
      this.bell.addEventListener("blur", event => {
        if (event.relatedTarget) this.bellFocused = false;
        else queueMicrotask(() => {
          if (this.bell.isConnected) this.bellFocused = document.activeElement === this.bell;
        });
      });

      this.dialog = this.element("dialog", "", "at-dialog");
      this.dialog.id = "at-questions-dialog";
      this.dialog.setAttribute("aria-labelledby", "at-questions-title");
      const header = this.element("header");
      const title = this.element("h2", "Questions", "modal-title");
      title.id = "at-questions-title";
      const close = this.button("Close", () => this.dialog.close());
      const headerActions = this.element("div", "", "modal-actions");
      headerActions.append(close);
      header.append(title, headerActions);
      this.message = this.element("p", "", "at-question-message");
      this.message.setAttribute("role", "status");
      this.form = this.element("form");
      this.form.addEventListener("submit", event => {
        event.preventDefault();
        void this.submit();
      });
      this.form.addEventListener("keydown", event => {
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
          event.preventDefault();
          if (!this.send.disabled) void this.submit();
        } else if (/^[1-9]$/.test(event.key) && !event.metaKey && !event.ctrlKey && !event.altKey &&
                   event.target !== this.text) {
          const choice = this.options.querySelectorAll("input")[Number(event.key) - 1];
          if (!choice || this.options.disabled) return;
          event.preventDefault();
          choice.checked = true;
          choice.dispatchEvent(new Event("change"));
          choice.focus();
        }
      });
      this.context = this.element("p", "", "at-question-context");
      this.contextText = document.createTextNode("");
      this.goTo = this.button("Go to request", () => this.goToRequest());
      this.goTo.className = "at-question-goto";
      this.context.append(this.contextText, this.goTo);
      this.prompt = this.element("div", "", "at-question-prompt");
      this.recommendation = this.element("p", "", "at-question-recommendation");
      this.options = this.element("fieldset");
      this.text = this.element("textarea");
      this.text.setAttribute("aria-label", "Free-text answer");
      this.text.placeholder = "Write an answer";
      this.text.rows = 3;
      this.text.maxLength = 12000;
      this.text.addEventListener("input", () => {
        const draft = this.draft(this.rows[this.index]);
        draft.text = this.text.value;
        draft.option = "";
        for (const option of this.options.querySelectorAll("input")) option.checked = false;
        this.refreshControls();
      });
      const actions = this.element("div", "", "at-question-actions modal-actions");
      this.previous = this.button("Previous", () => this.navigate(-1));
      this.position = this.element("span");
      this.position.setAttribute("aria-live", "polite");
      this.next = this.button("Next", () => this.navigate(1));
      this.send = this.element("button", "Answer", "modal-primary");
      this.send.type = "submit";
      const hint = this.element("span", /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ ↵" : "Ctrl+Enter", "at-question-hint");
      this.progress = this.element("div", "", "at-question-progress");
      this.progress.setAttribute("role", "status");
      const spinner = this.element("span", "", "worktree-spinner");
      spinner.setAttribute("aria-hidden", "true");
      this.progress.append(spinner, document.createTextNode("Sending answer…"));
      this.error = this.element("div", "", "at-question-error");
      this.error.setAttribute("role", "alert");
      actions.append(this.previous, this.position, this.next, hint, this.send);
      this.form.append(this.context, this.prompt, this.recommendation, this.options, this.text, this.progress, this.error, actions);
      this.dialog.append(header, this.message, this.form);
      this.dialog.addEventListener("close", () => {
        this.rendered = "";
        this.bell.setAttribute("aria-expanded", "false");
        if (document.activeElement === document.body) this.bell.focus({preventScroll: true});
      });
      this.bell.setAttribute("aria-expanded", "false");
      document.body.append(this.dialog);
    }

    // Opens on the first question of the request (or of its descendants), else on the current one.
    open(taskId = null) {
      if (!this.bell || this.bell.disabled) return false;
      const index = taskId ? this.indexFor(taskId) : -1;
      if (index >= 0) this.index = index;
      this.renderDialog();
      if (!this.dialog.open) this.dialog.showModal();
      this.bell.setAttribute("aria-expanded", "true");
      this.focusAnswer();
      void this.refresh(true);
      return true;
    }

    // ⌥Q: the next pending question, wrapping; the first one when the dialog is closed.
    openNext() {
      if (!this.rows.length) return this.open();
      if (this.dialog.open) this.index = (this.index + 1) % this.rows.length;
      else {
        const selected = this.indexFor(this.at?.selected);
        this.index = selected >= 0 ? selected : 0;
      }
      this.rendered = "";
      return this.open();
    }

    indexFor(taskId) {
      if (!taskId) return -1;
      const parents = new Map((this.at?.items || []).map(item => [item.id, item.parent_id]));
      return this.rows.findIndex(question => {
        for (let id = question.task_id, seen = new Set(); id && !seen.has(id); id = parents.get(id)) {
          if (id === taskId) return true;
          seen.add(id);
        }
        return false;
      });
    }

    focusAnswer() {
      if (!this.dialog.open || this.form.hidden) return;
      const choices = [...this.options.querySelectorAll("input")];
      const target = this.options.hidden ? this.text : choices.find(choice => choice.checked) || choices[0] || this.text;
      target?.focus({preventScroll: true});
    }

    goToRequest() {
      const question = this.rows[this.index];
      if (!question) return;
      this.dialog.close();
      this.at?.returnToTask?.();
      this.at?.select?.(question.task_id);
      this.at?.sidebar?.focusSelection?.();
    }

    questionFor(taskId) {
      return this.rows.find(question => question.task_id === taskId) || null;
    }

    // The pending question of the open request, as the last block above its prompt.
    paintBanner() {
      const area = document.getElementById("history-area");
      const composer = document.getElementById("history-composer");
      if (!area || !composer) return;
      if (!this.banner) {
        this.banner = this.element("div", "", "at-question-banner");
        this.banner.id = "at-question-banner";
        this.banner.setAttribute("role", "status");
        this.bannerText = this.element("div", "", "at-question-banner-text");
        this.bannerOpen = this.button("Answer", () => this.open(this.bannerTask));
        this.bannerOpen.className = "modal-primary";
        const label = this.element("span", "Question waiting", "at-question-banner-label");
        label.prepend(this.icon());
        this.banner.append(label, this.bannerText, this.bannerOpen);
      }
      if (this.banner.nextSibling !== composer) composer.before(this.banner);
      const question = this.at?.selected ? this.questionFor(this.at.selected) : null;
      this.banner.hidden = !question;
      if (!question) return;
      this.bannerTask = question.task_id;
      const key = this.key(question);
      if (this.banner.dataset.key === key) return;
      this.banner.dataset.key = key;
      this.bannerText.replaceChildren(window.ATMarkdown ? window.ATMarkdown(question.question) : question.question);
    }

    current(generation) {
      return this.generation === generation && this.at === window.AT &&
        this.slug === (this.at?.app?.projectSlug ?? this.at?.project ?? "");
    }

    async api(slug, suffix, signal, body) {
      const url = new URL("/api/at/questions" + suffix, window.location.origin);
      url.searchParams.set("project", slug);
      const options = {cache: "no-store", signal, headers: {Accept: "application/json"}};
      if (body !== undefined) {
        options.method = "POST";
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
      }
      const response = await fetch(url, options);
      const data = await response.json().catch(() => null);
      if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not update Questions.");
      return data;
    }

    async refresh(force = false) {
      this.sync();
      const generation = this.generation;
      if (!this.slug || (!force && (this.request || Date.now() - this.latest < QuestionInbox.refreshInterval))) return;
      this.request?.abort();
      const request = new AbortController();
      this.request = request;
      this.latest = Date.now();
      try {
        const data = await this.api(this.slug, "", AbortSignal.any([request.signal, AbortSignal.timeout(10000)]));
        if (!this.current(generation) || this.request !== request) return;
        if (!Array.isArray(data?.questions)) throw new Error("Questions could not be read.");
        this.readError = "";
        const shown = this.rows[this.index]?.number;
        this.rows = data.questions;
        const selected = this.rows.findIndex(question => question.number === shown);
        this.index = selected >= 0 ? selected : Math.min(this.index, Math.max(0, this.rows.length - 1));
        const active = new Set(this.rows.map(question => this.key(question)));
        for (const [key, draft] of this.drafts) {
          if (draft.project === this.slug && !active.has(key) && !this.pending.has(key)) {
            this.drafts.delete(key);
          }
        }
      } catch (error) {
        if (this.current(generation) && this.request === request && !request.signal.aborted) {
          this.readError = "Could not refresh the inbox. " + error.message;
        }
      } finally {
        if (this.current(generation) && this.request === request) {
          this.request = null;
          this.paint();
        }
      }
    }

    paint() {
      if (!this.bell) return;
      this.bell.disabled = !this.slug;
      const count = this.rows.length;
      const displayCount = count > 99 ? "99+" : String(count);
      if (this.count.textContent !== displayCount) this.count.textContent = displayCount;
      this.bell.title = this.readError || `Questions · ${count} outstanding`;
      this.bell.setAttribute("aria-label", `Questions, ${count} outstanding`);
      this.bell.classList.toggle("at-has-questions", count > 0);
      this.markRows();
      this.paintBanner();
      if (this.dialog.open) this.renderDialog();
    }

    markRows() {
      const sidebar = document.getElementById("at-sidebar");
      if (sidebar !== this.sidebar) {
        this.sidebarObserver.disconnect();
        this.sidebar = sidebar;
        if (sidebar) this.sidebarObserver.observe(sidebar, {childList: true, subtree: true});
      }
      if (!sidebar) return;
      const parents = new Map((this.at?.items || []).map(item => [item.id, item.parent_id]));
      const affected = new Map();
      for (const question of this.rows) {
        const visited = new Set();
        for (let id = question.task_id; id && !visited.has(id); id = parents.get(id)) {
          visited.add(id);
          affected.set(id, (affected.get(id) || 0) + 1);
        }
      }
      for (const row of sidebar.querySelectorAll(QuestionInbox.rowSelector)) {
        const count = affected.get(row.dataset.taskId) || 0;
        const title = row.querySelector(":scope > .at-task-title");
        if (!title) continue;
        let badge = title.querySelector(":scope > .at-question-mark");
        if (!count) {
          badge?.remove();
          this.describeTitle(title);
          continue;
        }
        if (!badge) {
          badge = this.element("span", "", "at-question-mark");
          badge.id = QuestionInbox.descriptionPrefix + ++this.markerSerial;
          badge.setAttribute("role", "img");
          badge.append(this.icon());
          title.prepend(badge);
        }
        const label = `${count} outstanding ${count === 1 ? "question" : "questions"} on this request or its children`;
        if (badge.getAttribute("aria-label") !== label) badge.setAttribute("aria-label", label);
        this.describeTitle(title, badge.id);
      }
    }

    describeTitle(title, attentionId = "") {
      if (!title) return;
      const previous = title.getAttribute("aria-describedby") || "";
      const ids = previous.split(/\s+/).filter(id => id && !id.startsWith(QuestionInbox.descriptionPrefix));
      if (attentionId) ids.push(attentionId);
      const next = ids.join(" ");
      if (next === previous) return;
      if (next) title.setAttribute("aria-describedby", next);
      else title.removeAttribute("aria-describedby");
    }

    key(question) { return JSON.stringify([this.slug, question.number]); }

    draft(question) {
      const key = this.key(question);
      if (!this.drafts.has(key)) this.drafts.set(key, {project: this.slug, text: "", option: "", error: ""});
      return this.drafts.get(key);
    }

    navigate(step) {
      this.index = Math.max(0, Math.min(this.rows.length - 1, this.index + step));
      this.renderDialog();
    }

    renderDialog() {
      const question = this.rows[this.index];
      this.form.hidden = !question;
      if (!question) {
        this.rendered = "";
        this.message.textContent = this.readError || "No more questions.";
        return;
      }
      const key = this.key(question);
      const draft = this.draft(question);
      if (this.rendered !== key) {
        this.rendered = key;
        this.contextText.data = `#${question.number} · ${question.task_title} · ${question.blocking ? "Blocking" : "Nonblocking"} · `;
        this.goTo.title = question.task_id;
        this.prompt.replaceChildren(window.ATMarkdown ? window.ATMarkdown(question.question) : question.question);
        this.recommendation.textContent = question.recommendation ? `Recommendation: ${question.recommendation}` : "";
        this.text.value = draft.text;
        this.options.hidden = !question.options.length;
        this.options.replaceChildren(this.element("legend", "Choices"));
        for (const option of question.options) {
          const choice = this.element("input");
          choice.type = "radio";
          choice.name = "at-question-choice";
          choice.checked = option === draft.option;
          choice.addEventListener("change", () => {
            draft.option = option;
            this.refreshControls();
          });
          const label = this.element("label");
          const number = this.options.querySelectorAll("input").length + 1;
          label.append(choice, this.element("span", option));
          if (number <= 9) label.append(this.element("kbd", String(number), "at-question-key"));
          this.options.append(label);
        }
      }
      this.previous.disabled = this.index === 0;
      this.next.disabled = this.index + 1 >= this.rows.length;
      this.position.textContent = `${this.index + 1} / ${this.rows.length}`;
      this.refreshControls();
    }

    refreshControls() {
      const question = this.rows[this.index];
      if (!question) return;
      const draft = this.draft(question);
      const busy = this.pending.has(this.key(question));
      const editable = question.can_answer && !busy && !this.readError;
      this.send.disabled = !editable || !(draft.option || draft.text).trim();
      this.text.readOnly = !editable;
      this.options.disabled = !editable;
      const labels = {queued: "Queued for the assigned worker.", sending: "Sending…",
                      unconfirmed: "Delivery is unconfirmed. Do not resend."};
      this.message.textContent = [this.readError, question.error || labels[question.status]].filter(Boolean).join(" ");
      this.progress.hidden = !busy;
      this.form.classList.toggle("at-question-sending", busy);
      this.error.textContent = draft.error;
      this.error.hidden = !draft.error;
    }

    async submit() {
      const question = this.rows[this.index];
      if (!question || this.send.disabled || !this.current(this.generation)) return;
      const draft = this.draft(question);
      const key = this.key(question);
      const generation = this.generation;
      const slug = this.slug;
      let answered = false;
      this.pending.add(key);
      draft.error = "";
      this.refreshControls();
      try {
        const data = await this.api(slug, `/${question.number}/answer`, AbortSignal.timeout(30000),
                                    {answer: (draft.option || draft.text).trim(), revision: question.revision});
        if (!this.current(generation)) return;
        if (data?.status === "delivered") {
          this.rows = this.rows.filter(row => row.number !== question.number);
          this.index = Math.min(this.index, Math.max(0, this.rows.length - 1));
          this.drafts.delete(key);
          answered = true;
        } else if (data?.status === "queued") {
          question.status = "queued";
          question.can_answer = false;
        }
      } catch (error) {
        if (this.current(generation)) draft.error = error.message;
      } finally {
        this.pending.delete(key);
        if (this.current(generation)) {
          this.paint();
          if (answered && this.dialog.open) {
            if (this.rows.length) this.focusAnswer();
            else this.dialog.close();
          }
          void this.refresh(true);
        }
      }
    }
  }

  const inbox = new QuestionInbox();
  const sync = () => {
    inbox.sync();
    queueMicrotask(() => inbox.markRows());
    void inbox.refresh();
  };
  for (const event of ["at:ready", "at:data", "at:select"]) window.addEventListener(event, sync);
  window.addEventListener("at:meters", () => {
    if (!inbox.at) return;
    const mounted = inbox.bell !== null;
    inbox.mount();
    if (!mounted) inbox.paint();
  });
  window.setInterval(sync, QuestionInbox.refreshInterval);
  sync();
})();
