(() => {
  "use strict";

  if (!document.documentElement.hasAttribute("data-agentoon-desktop")) return;

  class UsageUI {
    static node(tag, text = "", className = "") {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    static button(text, action, icon = "") {
      const button = UsageUI.node("button", icon ? "" : text, "at-usage-button");
      button.type = "button";
      if (icon) {
        const glyph = UsageUI.node("span", "", `codicon codicon-${icon}`);
        glyph.setAttribute("aria-hidden", "true");
        button.append(glyph);
        button.title = text;
        button.setAttribute("aria-label", text);
      }
      button.addEventListener("click", action);
      return button;
    }
  }

  class ConversationSurface {
    static navigationButtons = [
      "#history-btn", "#vscode-history-btn", "#terminal-history-more", "#view-terminals",
      "#view-project", "#view-search", "#view-git", "#root-file-history-toggle", ".tree-row.file",
      "#mobile-history-filter-toggle", "#conversation-outline-toggle", "#terminal-debug-toggle",
      "#session-description-toggle", "#problems-toggle",
    ].join(", ");
    static navigationActions = new Set([
      "toggle-history", "view-terminals", "open-files-panel", "open-file-search", "open-git-panel",
    ]);
    static filePanes = ["editor-area", "file-history-diff-pane", "git-review-area"];
    static fileTabs = ["view-project", "view-search", "view-git"];

    #surface = UsageUI.node("section", "", "at-conversation");
    #feedback = UsageUI.node("p", "", "at-conversation-feedback");
    #list = UsageUI.node("ol", "", "at-conversation-list");
    #rows = new Map();
    #rendered = null;
    #madeInert = new Set();
    #observer = new MutationObserver(() => this.#checkNavigation());
    #size = new ResizeObserver(() => { if (this.visible) this.#cover(); });
    #main = null;
    #bar = null;
    #navigation = "";
    #returnFocus = null;
    #pointerFocus = null;

    constructor(changed) {
      this.changed = changed;
      this.button = UsageUI.button("Conversation", () => this.#toggle(), "quote");
      this.button.id = "at-conversation-toggle";
      const title = window.AT?.app?.shortcutTitle?.("Conversation", "at-conversation");
      if (title) this.button.title = title;
      this.button.setAttribute("aria-pressed", "false");
      this.button.setAttribute("aria-controls", "at-conversation");
      this.button.addEventListener("pointerdown", () => {
        this.#pointerFocus = document.activeElement;
      });
      this.#surface.id = "at-conversation";
      this.#surface.tabIndex = 0;
      this.#surface.hidden = true;
      this.#surface.setAttribute("aria-label", "Request conversation");
      this.#feedback.setAttribute("role", "status");
      this.#surface.append(this.#feedback, this.#list);
      this.#surface.addEventListener("keydown", event => this.#escape(event));
      this.button.addEventListener("keydown", event => {
        this.#pointerFocus = null;
        this.#escape(event);
      });
      document.addEventListener("click", event => {
        const button = event.target.closest?.(ConversationSurface.navigationButtons);
        if (button && !button.disabled) this.dismiss();
      }, true);
      document.addEventListener("keydown", event => {
        if (!this.visible || event.defaultPrevented || document.querySelector("dialog[open]")) return;
        const app = window.AT?.app;
        const binding = app?.eventToBinding?.(event);
        if (binding && ConversationSurface.navigationActions.has(app.bindingMap?.()[binding])) this.dismiss();
      }, true);
    }

    get visible() { return !this.#surface.hidden; }

    mount(main, bar) {
      if (this.#main !== main || this.#bar !== bar) this.dismiss();
      this.#main = main;
      this.#bar = bar;
      if (!main || !bar) return;
      if (this.#surface.parentNode !== main) main.append(this.#surface);
      if (this.button.parentNode !== bar) {
        const view = bar.querySelector("#history-btn");
        if (view) view.after(this.button);
        else bar.prepend(this.button);
      }
      if (this.visible) this.#checkNavigation();
    }

    #toggle() {
      if (this.visible) {
        this.dismiss(true);
        return;
      }
      if (!this.#main || !this.#bar) return;
      const focused = this.#pointerFocus;
      this.#returnFocus = this.#main.contains(focused) ? focused : this.button;
      this.#pointerFocus = null;
      this.#surface.hidden = false;
      this.button.classList.add("on");
      this.button.setAttribute("aria-pressed", "true");
      this.#navigation = this.#nativeDestination();
      this.#observer.observe(this.#main, {childList: true});
      for (const id of [...ConversationSurface.filePanes, ...ConversationSurface.fileTabs]) {
        const node = document.getElementById(id);
        if (node) this.#observer.observe(node, {attributes: true, attributeFilter: ["class", "aria-selected"]});
      }
      this.#size.observe(this.#main);
      this.#size.observe(this.#bar);
      const composer = document.getElementById("history-composer");
      if (composer) this.#size.observe(composer);
      this.#fit();
      this.#cover();
      this.#surface.focus({preventScroll: true});
      this.changed();
    }

    dismiss(restoreFocus = false) {
      this.#pointerFocus = null;
      if (!this.visible) return;
      const surfaceFocused = this.#surface.contains(document.activeElement);
      this.#observer.disconnect();
      this.#size.disconnect();
      this.#surface.hidden = true;
      this.button.classList.remove("on");
      this.button.setAttribute("aria-pressed", "false");
      for (const node of this.#madeInert) node.inert = false;
      this.#madeInert.clear();
      if (restoreFocus) {
        const target = this.#returnFocus;
        if (target?.isConnected && target.getClientRects().length && !target.closest("[inert]")) {
          target.focus({preventScroll: true});
        } else {
          this.button.focus({preventScroll: true});
        }
      } else if (surfaceFocused) {
        this.button.focus({preventScroll: true});
      }
      this.reset();
      this.#returnFocus = null;
      this.changed();
    }

    #escape(event) {
      if (!this.visible || event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      this.dismiss(true);
    }

    // The prompt stays below the conversation, so Dan can answer without leaving it.
    #composer() {
      const area = document.getElementById("history-area");
      const composer = document.getElementById("history-composer");
      return area?.parentNode === this.#main && !area.classList.contains("hidden") && composer?.getClientRects().length ? composer : null;
    }

    #fit() {
      if (!this.visible) return;
      const composer = this.#composer();
      const bottom = composer ? composer.getBoundingClientRect().top - this.#main.getBoundingClientRect().top : this.#bar.offsetTop;
      this.#surface.style.height = `${Math.max(0, Math.min(bottom, this.#bar.offsetTop))}px`;
    }

    #cover() {
      const composer = this.#composer();
      const area = composer?.parentNode;
      for (const node of this.#madeInert) {
        if (node.parentNode !== this.#main && node.parentNode !== area || node === area) {
          node.inert = false;
          this.#madeInert.delete(node);
        }
      }
      for (const node of this.#main.children) {
        if (node === area) {
          for (const child of area.children) {
            if (child !== composer && !child.inert) {
              child.inert = true;
              this.#madeInert.add(child);
            }
          }
        } else if (node !== this.#bar && node !== this.#surface && !node.inert) {
          node.inert = true;
          this.#madeInert.add(node);
        }
      }
      this.#fit();
    }

    #nativeDestination() {
      const file = window.AT?.app?.activeFileKey;
      const pane = ConversationSurface.filePanes.find(id => document.querySelector(`#${id}:not(.hidden)`));
      const tab = ConversationSurface.fileTabs.find(id => document.querySelector(`#${id}[aria-selected="true"]`));
      return file || pane || tab ? JSON.stringify([file, pane, tab]) : "";
    }

    #checkNavigation() {
      const destination = this.#nativeDestination();
      if (destination && destination !== this.#navigation) {
        this.dismiss();
      } else {
        this.#navigation = destination;
        this.#cover();
      }
    }

    reset() {
      this.#returnFocus = this.button;
      this.#list.replaceChildren();
      this.#rows.clear();
      this.#surface.scrollTop = 0;
      this.#rendered = null;
      this.render(undefined);
    }

    render(data) {
      if (!this.visible || this.#rendered === data) return;
      this.#rendered = data;
      const entries = data?.entries ?? [];
      const atEnd = this.#surface.scrollHeight - this.#surface.scrollTop - this.#surface.clientHeight <= 4;
      const message = data === undefined ? "Loading conversation…" : !data ? "Conversation unavailable"
        : data.partial ? "Some earlier messages are unavailable."
        : entries.length ? "" : "No messages yet";
      if (this.#feedback.textContent !== message) this.#feedback.textContent = message;
      if (this.#feedback.hidden !== !message) this.#feedback.hidden = !message;
      const rows = new Map();
      const repeats = new Map();
      for (const entry of entries) {
        const signature = JSON.stringify([entry.at, entry.speaker, entry.kind, entry.text]);
        const count = repeats.get(signature) ?? 0;
        repeats.set(signature, count + 1);
        const key = count + signature;
        rows.set(key, this.#rows.get(key) || this.#entry(entry));
      }
      const scrolled = this.#surface.scrollTop > 0;
      const top = scrolled ? this.#surface.getBoundingClientRect().top : 0;
      const anchor = scrolled ? [...this.#rows].find(([key, row]) =>
        rows.has(key) && row.getBoundingClientRect().bottom > top)?.[1] : null;
      const before = anchor?.getBoundingClientRect().top;
      for (const [key, row] of this.#rows) if (!rows.has(key)) row.remove();
      let index = 0;
      for (const row of rows.values()) {
        const current = this.#list.children[index++];
        if (current !== row) this.#list.insertBefore(row, current || null);
      }
      if (atEnd && !window.getSelection()?.toString()) this.#surface.scrollTop = this.#surface.scrollHeight;
      else if (anchor) this.#surface.scrollTop += anchor.getBoundingClientRect().top - before;
      this.#rows = rows;
    }

    #entry(entry) {
      const item = UsageUI.node("li");
      const date = new Date(entry.at);
      const time = UsageUI.node("time", Number.isNaN(date.getTime()) ? entry.at : date.toLocaleString());
      time.dateTime = entry.at;
      time.title = entry.at;
      item.dataset.kind = entry.kind;
      const heading = UsageUI.node("header");
      heading.append(UsageUI.node("strong", entry.speaker));
      if (entry.at) heading.append(time);
      const text = window.ATMarkdown ? window.ATMarkdown(entry.text) : UsageUI.node("span", entry.text);
      text.classList.add("at-conversation-text");
      item.append(heading, text);
      return item;
    }
  }

  class TaskInsights {
    static interval = 5000;
    static integer = new Intl.NumberFormat();
    static compact = new Intl.NumberFormat(undefined, {notation: "compact", maximumFractionDigits: 1});
    static percent = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});
    static states = {in_progress: "In progress", blocked: "Blocked", backlog: "Backlog", done: "Done"};
    static roles = {browser: "Browser", code: "Coder", domain: "Domain expert", ops: "DevOps", reader: "Reader",
                    ux: "UX", task: "Project expert", shared: "Shared"};
    static coverage = {empty: "No bound runs", unavailable: "Usage unavailable", partial: "Partial coverage",
                       complete: "Measured usage"};

    #scope = {project: "", task: null};
    #requests = new Map();
    #loaded = new Map();
    #next = new Map();
    #dialog;
    #title;
    #body;
    #descendants;
    #scopeControl;
    #reset;
    #actions;
    #meters;
    #conversation;
    #usage;
    #usageLong = UsageUI.node("span", "", "at-usage-long");
    #usageShort = UsageUI.node("span", "", "at-usage-short");
    #insights;
    #source;
    #mode = null;
    #rendered = null;
    #mountObserver = new MutationObserver(() => this.sync());
    #main = null;
    #bar = null;

    constructor() {
      this.#conversation = new ConversationSurface(() => this.#conversationChanged());
      this.#usage = UsageUI.button("", () => this.#show("usage", this.#usage));
      this.#usage.id = "at-task-usage";
      for (const label of [this.#usageLong, this.#usageShort]) label.setAttribute("aria-hidden", "true");
      this.#usage.append(this.#usageLong, this.#usageShort);
      this.#insights = UsageUI.button("Insights", () => this.#show("insights", this.#insights), "graph");
      for (const button of [this.#usage, this.#insights]) button.setAttribute("aria-haspopup", "dialog");
      this.#meters = UsageUI.node("div");
      this.#meters.id = "at-usage-meters";

      this.#dialog = UsageUI.node("dialog", "", "at-usage-dialog at-dialog");
      this.#title = UsageUI.node("h2");
      this.#title.id = "at-usage-dialog-title";
      this.#dialog.setAttribute("aria-labelledby", this.#title.id);
      const heading = UsageUI.node("header", "", "at-usage-heading");
      heading.append(this.#title);
      const close = UsageUI.button("Close", () => this.#dialog.close());
      close.autofocus = true;
      this.#reset = UsageUI.button("Reset usage", () => void this.#resetUsage());
      this.#reset.title = "Start counting this request's tokens from zero again";
      this.#actions = UsageUI.node("footer", "", "at-usage-actions");
      this.#actions.append(this.#reset, close);
      this.#descendants = UsageUI.node("input");
      this.#descendants.type = "checkbox";
      this.#descendants.addEventListener("change", () => this.sync());
      this.#scopeControl = UsageUI.node("label");
      this.#scopeControl.append(this.#descendants, " Include all child requests");
      this.#body = UsageUI.node("section", "", "at-usage-content");
      this.#body.tabIndex = 0;
      this.#body.setAttribute("aria-label", "Details");
      this.#dialog.append(heading, this.#scopeControl, this.#body, this.#actions);
      this.#dialog.addEventListener("close", () => this.#closed());

      for (const event of ["at:ready", "at:data", "at:select"]) window.addEventListener(event, () => this.sync());
      document.addEventListener("visibilitychange", () => this.sync());
      window.setInterval(() => this.sync(), TaskInsights.interval);
      this.sync();
    }

    #mount() {
      const main = document.getElementById("main");
      const bar = main?.querySelector("#bottombar") ?? null;
      if (main !== this.#main || bar !== this.#bar) {
        this.#mountObserver.disconnect();
        if (main) this.#mountObserver.observe(main, {childList: true});
        if (bar) this.#mountObserver.observe(bar, {childList: true});
        this.#main = main;
        this.#bar = bar;
      }
      this.#conversation.mount(main, bar);
      const previous = this.#meters.querySelector("#status-usage");
      const meter = bar?.querySelector("#status-usage") ?? previous;
      if (bar && meter) {
        const remount = this.#meters.parentNode !== bar;
        if (meter !== previous) this.#meters.replaceChildren(meter, this.#usage);
        if (remount) bar.append(this.#meters);
        if (remount || meter !== previous) {
          window.dispatchEvent(new CustomEvent("at:meters", {detail: this.#meters}));
        }
      }
      const insightMount = document.getElementById("at-insights");
      if (insightMount && this.#insights.parentNode !== insightMount) insightMount.append(this.#insights);
      if (!this.#dialog.isConnected) document.body.append(this.#dialog);
    }

    #conversationChanged() {
      if (this.#conversation.visible) {
        this.#poll("conversation");
        this.#conversation.render(this.#readback("conversation"));
      } else {
        const pending = this.#requests.get("conversation");
        if (pending) this.#cancel("conversation", pending);
        this.#loaded.delete("conversation");
        this.#next.delete(this.#key("conversation"));
      }
    }

    #selection() {
      const at = window.AT;
      const project = at?.app?.projectSlug ?? at?.project ?? "";
      return {project, task: at?.project === project ? at.selected : null};
    }

    sync() {
      this.#mount();
      const {project, task} = this.#selection();
      if (project !== this.#scope.project || task !== this.#scope.task) {
        const changedProject = project !== this.#scope.project;
        this.#scope = {project, task};
        this.#descendants.checked = false;
        for (const [kind, request] of this.#requests) {
          if (kind !== "insights" || changedProject) this.#cancel(kind, request);
        }
        const preserve = changedProject ? null : this.#loaded.get("insights");
        this.#loaded.clear();
        if (preserve) this.#loaded.set("insights", preserve);
        this.#next.clear();
        this.#rendered = null;
        if (changedProject || !task) this.#conversation.dismiss();
        else if (this.#conversation.visible) this.#conversation.reset();
        if (this.#dialog.open && this.#mode !== "insights" && !task) this.#dialog.close();
      }
      this.#conversation.button.hidden = this.#usage.hidden = !project || !task;
      this.#insights.disabled = !project;
      if (this.#meters.isConnected && task) this.#poll("usage");
      if (this.#dialog.open && this.#mode === "insights") this.#poll("insights");
      if (this.#conversation.visible) this.#poll("conversation");
      this.#render();
    }

    #key(kind) {
      const {project, task} = this.#scope;
      return JSON.stringify([kind, project, kind === "insights" ? null : task,
                             kind === "usage" && this.#descendants.checked]);
    }

    #show(mode, source) {
      this.#mode = mode;
      this.#source = source;
      this.#rendered = null;
      this.#dialog.showModal();
      this.sync();
    }

    #closed() {
      if (this.#dialog.open) return;
      const pending = this.#requests.get(this.#mode);
      if (pending && this.#mode !== "usage") this.#cancel(this.#mode, pending);
      this.#mode = null;
      const focus = document.activeElement;
      if (this.#source?.isConnected && (focus === document.body || this.#dialog.contains(focus))) {
        this.#source.focus({preventScroll: true});
      }
    }

    #cancel(kind, request) {
      this.#requests.delete(kind);
      this.#next.delete(request.key);
      request.controller.abort();
    }

    #poll(kind) {
      const {project, task} = this.#scope;
      if (document.hidden || !project || (kind !== "insights" && !task)) return;
      const key = this.#key(kind);
      const pending = this.#requests.get(kind);
      if (pending?.key === key && !pending.controller.signal.aborted) return;
      if (pending) this.#cancel(kind, pending);
      if (Date.now() < (this.#next.get(key) ?? 0)) return;
      this.#next.set(key, Date.now() + TaskInsights.interval);
      const controller = new AbortController();
      const params = new URLSearchParams({project});
      if (kind !== "insights") params.set("task", task);
      if (kind === "usage") params.set("descendants", this.#descendants.checked);
      const request = {key, controller};
      this.#requests.set(kind, request);
      void this.#read(kind, params, request);
    }

    async #read(kind, params, request) {
      let data = null;
      try {
        const timeout = setTimeout(() => request.controller.abort(), 15000);
        try {
          const response = await fetch(`/api/at/${kind}?${params}`, {
            signal: request.controller.signal, cache: "no-store", headers: {Accept: "application/json"},
          });
          if (response.ok) data = await response.json();
        } finally {
          clearTimeout(timeout);
        }
      } catch {
        data = null;
      }
      if (this.#requests.get(kind) !== request) return;
      this.#requests.delete(kind);
      const selected = this.#selection();
      if (request.key !== this.#key(kind) || selected.project !== this.#scope.project ||
          (kind !== "insights" && selected.task !== this.#scope.task)) return;
      this.#loaded.set(kind, {key: request.key, data});
      this.#render();
    }

    #readback(kind) {
      const saved = this.#loaded.get(kind);
      return saved?.key === this.#key(kind) ? saved.data : undefined;
    }

    #renderUsage(usage) {
      const tokens = usage?.totals?.total_tokens;
      const cache = usage?.totals?.cache_percent;
      const state = TaskInsights.coverage[usage?.coverage];
      const shortTokens = tokens == null ? "—" : TaskInsights.compact.format(tokens);
      const shortCache = cache == null ? "—" : `${TaskInsights.percent.format(cache)}%`;
      const cacheLabel = cache == null ? "cache —" : `${shortCache} cache`;
      const longLabel = tokens == null ? (usage === undefined ? "Request tokens" : state || "Usage unavailable")
        : `${shortTokens} request tokens · ${cacheLabel}`;
      const shortLabel = `${shortTokens} · ${shortCache}`;
      const observed = tokens == null ? "observed tokens unavailable" : `${TaskInsights.integer.format(tokens)} observed tokens`;
      const rate = cache == null ? "cache hit rate unavailable" : `cache hit rate ${shortCache}`;
      const coverage = usage === undefined ? "loading" : (state || "usage unavailable").toLowerCase();
      const description = `Request usage details: ${observed}; ${rate}; ${coverage}.`;
      if (this.#usageLong.textContent !== longLabel) this.#usageLong.textContent = longLabel;
      if (this.#usageShort.textContent !== shortLabel) this.#usageShort.textContent = shortLabel;
      if (this.#usage.title !== description) {
        this.#usage.title = description;
        this.#usage.setAttribute("aria-label", description);
      }
    }

    #render() {
      this.#conversation.render(this.#readback("conversation"));
      this.#renderUsage(this.#readback("usage"));
      if (!this.#dialog.open) return;
      const panel = this.#mode;
      const data = this.#readback(panel);
      const signature = JSON.stringify([panel, this.#key(panel), data]);
      if (this.#rendered === signature) return;
      this.#rendered = signature;
      const sameScope = this.#body.dataset.scope === this.#key(panel);
      const scrollTop = sameScope ? this.#body.scrollTop : 0;
      this.#body.dataset.scope = this.#key(panel);
      this.#title.textContent = panel === "insights" ? "Project insights" : "Request usage";
      this.#scopeControl.hidden = this.#reset.hidden = panel !== "usage";
      this.#body.replaceChildren();
      if (!data) this.#body.append(UsageUI.node("p", data === undefined ? "Loading…" : "Unavailable"));
      else if (panel === "insights") this.#project(data);
      else this.#details(data);
      this.#body.scrollTop = scrollTop;
    }

    #project(data) {
      for (const [label, values] of [["Requests by state", data.tickets], ["Agent runs by role", data.managed_runs]]) {
        this.#body.append(UsageUI.node("h3", label));
        const list = UsageUI.node("ul");
        for (const [key, count] of Object.entries(values || {})) {
          const name = TaskInsights.states[key] || TaskInsights.roles[key] || key;
          list.append(UsageUI.node("li", `${name}: ${TaskInsights.integer.format(count)}`));
        }
        this.#body.append(list);
      }
      this.#body.append(UsageUI.node("h3", "Project token usage"));
      this.#details(data.usage);
    }

    static reasons = {
      unbound_managed_run: "an agent run has no saved session record, so its tokens are not counted",
      unknown_model: "some tokens could not be matched to a model",
      missing_native_transcript: "a run's transcript file is gone",
      no_supported_usage_records: "a run's transcript has no token counts",
      unavailable_terminal_binding: "an agent run's session record could not be verified",
      invalid_terminal_binding: "an agent run's session record could not be verified",
      invalid_desktop_binding: "an agent run's session record could not be verified",
      mismatched_desktop_binding: "an agent run's session record could not be verified",
      invalid_provider_binding: "an agent run's session record could not be verified",
      invalid_saved_native_binding: "an agent run's session record could not be verified",
      invalid_or_linked_receipt: "an agent run's session record could not be verified",
      invalid_context: "some prompt counters could not be read",
      missing_usage_components: "some entries lack part of the token breakdown",
      missing_cumulative_components: "some entries lack part of the token breakdown",
    };

    static reason(issue) {
      return TaskInsights.reasons[issue] || "some token counts in a transcript could not be verified";
    }

    // Confirmed inside the dialog: a TermDeck modal would open behind this top-layer <dialog>.
    #resetUsage() {
      const restore = [...this.#actions.childNodes];
      const question = UsageUI.node("span", "Count this request's tokens from zero? Earlier usage is hidden, not deleted.",
                                    "at-usage-confirm");
      const cancel = UsageUI.button("Cancel", () => this.#actions.replaceChildren(...restore));
      const confirm = UsageUI.button("Reset", async () => {
        const {project, task} = this.#scope;
        confirm.disabled = cancel.disabled = true;
        try {
          const response = await fetch(`/api/at/usage/reset?${new URLSearchParams({project, task})}`, {method: "POST"});
          if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "Reset failed");
          this.#actions.replaceChildren(...restore);
          this.#loaded.delete("usage");
          this.#next.clear();
          this.#rendered = null;
          this.sync();
        } catch (error) {
          question.textContent = error.message;
          cancel.disabled = false;
        }
      });
      confirm.classList.add("danger");
      this.#dialog.addEventListener("close", () => this.#actions.replaceChildren(...restore), {once: true});
      this.#actions.replaceChildren(question, cancel, confirm);
      cancel.focus();
    }

    #details(data) {
      if (!data) return;
      if (data.reset_at) {
        this.#body.append(UsageUI.node("p", `Counting since ${new Date(data.reset_at).toLocaleString()}`, "at-usage-muted"));
      }
      const note = data.coverage === "partial" ? "Some usage is not counted" : TaskInsights.coverage[data.coverage] || "Usage unavailable";
      const threads = data.threads ? ` · ${data.threads_with_usage}/${data.threads} threads measured` : "";
      this.#body.append(UsageUI.node("p", note + threads));
      if (data.issues?.length) {
        const reasons = [...new Set(data.issues.map(TaskInsights.reason))];
        const list = UsageUI.node("ul", "", "at-usage-muted");
        for (const reason of reasons) list.append(UsageUI.node("li", reason));
        this.#body.append(list);
      }
      const rows = (data.models || []).map(row => [`${row.provider} · ${row.model || "Unknown model"}`, row]);
      if (!rows.length) return this.#breakdown(data);
      const grid = UsageUI.node("div", "", "at-usage-metrics");
      const priced = data.models.every(model => Object.hasOwn(model, "cost_usd"));
      const totals = priced ? {...data.totals, cost_usd: data.models.every(model => Number.isFinite(model.cost_usd))
        ? data.models.reduce((sum, model) => sum + model.cost_usd, 0) : null} : data.totals;
      for (const [label, row] of [["Total observed", totals], ...rows]) {
        const item = UsageUI.node("section", "", "at-usage-metric");
        item.append(UsageUI.node("h3", label), this.#metrics(row, row === totals ? data.models.some(model => model.provider === "claude")
          : row.provider === "claude"));
        grid.append(item);
      }
      this.#body.append(grid);
      this.#breakdown(data);
    }

    #breakdown({roles, context}) {
      if (roles?.length) {
        const table = UsageUI.node("table", "", "at-usage-roles");
        const head = table.createTHead().insertRow();
        for (const name of ["Role", "Input", "Cache read", "Output", "Total"]) {
          head.append(UsageUI.node("th", name));
        }
        const body = table.createTBody();
        for (const role of roles) {
          const row = body.insertRow();
          row.append(UsageUI.node("th", TaskInsights.roles[role.role] || role.role));
          for (const key of ["input_tokens", "cache_read_tokens", "output_tokens", "total_tokens"]) {
            row.insertCell().textContent = role[key] == null ? "—" : TaskInsights.integer.format(role[key]);
          }
        }
        this.#body.append(table);
      }
      if (!context?.requests) return;
      const entries = Object.entries(context).filter(([name, size]) => name !== "requests" && size > 0)
        .sort((a, b) => b[1] - a[1]);
      const total = entries.reduce((sum, [, bytes]) => sum + bytes, 0);
      const size = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KiB" : (n / 1048576).toFixed(1) + " MiB";
      const section = UsageUI.node("section", "", "at-usage-breakdown");
      section.append(UsageUI.node("h3", "Prompt content · " + size(total) + " across " +
        TaskInsights.integer.format(context.requests) + (context.requests === 1 ? " API request" : " API requests")));
      for (const [name, bytes] of entries) {
        const line = UsageUI.node("div");
        const bar = UsageUI.node("progress");
        bar.max = total;
        bar.value = bytes;
        const label = name.replace(/^result:/, "Result · ");
        bar.setAttribute("aria-label", label);
        line.title = TaskInsights.integer.format(bytes) + " bytes";
        line.append(UsageUI.node("span", label), bar, UsageUI.node("span", size(bytes)));
        section.append(line);
      }
      section.append(UsageUI.node("p", "Includes repeated history in measured requests. Providers report token totals separately.", "at-usage-muted"));
      this.#body.append(section);
    }

    #metrics(row, claude) {
      const values = UsageUI.node("dl");
      const fields = [["Tokens", row.total_tokens], ["Input", row.input_tokens],
                      ["Output", row.output_tokens], ["Cache read", row.cache_read_tokens]];
      if (Object.hasOwn(row, "cost_usd")) {
        values.append(UsageUI.node("dt", "Est. USD"), UsageUI.node("dd", Number.isFinite(row.cost_usd)
          ? row.cost_usd.toLocaleString("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 2}) : "Unavailable"));
      }
      if (row.cache_eligible_input_tokens != null && row.cache_eligible_read_tokens != null) {
        fields.push(["Uncached input", row.cache_eligible_input_tokens - row.cache_eligible_read_tokens]);
      }
      if (row.reasoning_output_tokens != null) fields.push(["Reasoning output", row.reasoning_output_tokens]);
      if (claude) fields.push(["Cache creation", row.cache_creation_tokens]);
      for (const [label, value] of fields) {
        values.append(UsageUI.node("dt", label),
                      UsageUI.node("dd", value == null ? "—" : TaskInsights.integer.format(value)));
      }
      const cache = row.cache_percent == null ? "—" : `${TaskInsights.percent.format(row.cache_percent)}%`;
      values.append(UsageUI.node("dt", "Cache hit rate"),
                    UsageUI.node("dd", `${cache} · ${row.cache_events}/${row.events} events observed`));
      return values;
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => new TaskInsights(), {once: true});
  } else {
    new TaskInsights();
  }
})();
