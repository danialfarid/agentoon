(() => {
  "use strict";

  if (!document.documentElement.hasAttribute("data-agentoon-desktop")) return;

  const chatty = snapshot => !!snapshot && (snapshot.coordinator === true || snapshot.chat === true);

  class TaskDrafts {
    drafts = new Map();
    owners = new WeakMap();

    key(project, id) {
      return `agentoon.draft.${encodeURIComponent(project)}.${encodeURIComponent(id)}`;
    }

    task(project, id) {
      const key = this.key(project, id);
      if (!this.drafts.has(key)) {
        let text = null, provenance = null, replacement = null;
        try {
          text = localStorage.getItem(key);
          provenance = localStorage.getItem(`${key}.provenance`);
          replacement = sessionStorage.getItem(`${key}.replacement`);
        } catch (_) { /* browser storage disabled */ }
        this.drafts.set(key, {key, project, id, provenance, replacement, hasDraft: text !== null, markdownPromptDraft: text ?? "",
          promptQueue: [], revision: 0});
      }
      return this.drafts.get(key);
    }

    bind(view, draft) {
      this.owners.set(view, draft);
      view.markdownPromptDraft = draft.markdownPromptDraft;
    }

    replaceSession(draft, replacement) {
      draft.replacement = replacement;
      try {
        if (replacement) sessionStorage.setItem(draft.key + ".replacement", replacement);
        else sessionStorage.removeItem(draft.key + ".replacement");
      } catch (_) { return; }
    }

    owner(view) {
      return view && (this.owners.get(view) || (this.drafts.get(view.key) === view ? view : null));
    }

    recovery(draft) {
      const key = `${draft.key}.standalone-unsent`;
      try { return localStorage.getItem(key) ?? draft.standaloneUnsent; }
      catch (_) { return draft.standaloneUnsent; }
    }

    saveRecovery(draft, text) {
      const key = `${draft.key}.standalone-unsent`;
      draft.standaloneUnsent = text || undefined;
      try {
        if (text) localStorage.setItem(key, text);
        else localStorage.removeItem(key);
      } catch (_) { /* browser storage disabled */ }
    }

    join(first, second) {
      return second && second !== first ? `${first}\n\n${second}` : first;
    }

    restore(draft, text) {
      if (text === draft.markdownPromptDraft) return;
      draft.unshownRestored = draft.unshownRestored ? this.join(text, draft.unshownRestored) : text;
      this.write(draft, this.join(text, draft.markdownPromptDraft), true);
    }

    template(item) {
      return item?.notes?.trim() ? item.notes : item?.summary ?? "";
    }

    visible(draft, item, fresh) {
      if (!fresh && (draft.provenance === "seed" || (!draft.provenance &&
          draft.markdownPromptDraft === this.template(item)))) return "";
      return draft.markdownPromptDraft;
    }

    seed(draft, item) {
      if (!draft || draft.hasDraft || !item) return false;
      this.write(draft, this.template(item), true, "seed");
      return true;
    }

    write(draft, text, preserveAll = false, provenance = "user") {
      let value = String(text || "");
      if (!preserveAll && draft.markdownPromptDraft.length <= 20000) value = value.slice(0, 20000);
      if (!draft.hasDraft || value !== draft.markdownPromptDraft || draft.provenance !== provenance) draft.revision++;
      draft.provenance = provenance;
      draft.hasDraft = true;
      draft.markdownPromptDraft = value;
      try {
        localStorage.setItem(draft.key, value);
        localStorage.setItem(`${draft.key}.provenance`, provenance);
      } catch (_) { /* browser storage disabled */ }
    }
  }

  class LaunchPicker {
    constructor(app, footer, wrap) {
      this.app = app;
      this.footer = footer;
      this.wrap = wrap;
      this.controls = document.createElement("div");
      this.controls.className = "at-launch-picker";
      this.provider = document.createElement("select");
      this.provider.setAttribute("aria-label", "Provider");
      for (const [value, label] of [["codex", "Codex"], ["claude", "Claude"]]) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        this.provider.append(option);
      }
      this.model = document.createElement("select");
      this.model.id = "at-launch-model";
      this.model.setAttribute("aria-label", "Model");
      const field = document.createElement("label");
      field.id = "at-launch-effort-field";
      this.effort = document.createElement("select");
      this.effort.id = "at-launch-effort";
      this.effort.setAttribute("aria-label", "Reasoning effort");
      field.append(this.effort);
      this.permission = document.createElement("select");
      this.permission.id = "at-launch-permission";
      this.permission.setAttribute("aria-label", "Permission");
      this.permission.title = "Permission the agent starts with";
      this.controls.setAttribute("role", "group");
      this.controls.setAttribute("aria-label", "Starting model");
      this.controls.append(this.provider, this.model, field, this.permission);
      footer.append(this.controls);
      this.provider.onchange = () => { this.populate(); this.fillPermissions(); void this.discover(); };
      this.fillPermissions();
      this.model.onfocus = () => void this.discover();
      this.permission.onfocus = () => { if (this.permission.options.length <= 1) this.fillPermissions(); };
      this.model.onchange = () => this.fillEfforts();
    }

    configure(catalog) {
      if (!catalog) return;
      const project = window.AT.project;
      if (this.project === project && this.model.value) return;
      this.project = project;
      this.catalog = catalog;
      this.provider.value = catalog.codex?.length ? "codex" : "claude";
      this.populate();
      this.fillPermissions();
    }

    async discover() {
      const provider = this.provider.value;
      const project = this.project;
      const entries = await this.app.agentModelSuggestions(provider);
      if (this.project !== project || provider !== this.provider.value || !entries.length) return;
      if (!entries.some(model => this.levels(model).length)) return;
      this.catalog[provider] = entries;
      this.populate();
    }

    levels(model) {
      return model.efforts.filter(level => !["minimal", "none", "low"].includes(level));
    }

    populate() {
      const entries = (this.catalog?.[this.provider.value] || []).filter(model => this.levels(model).length);
      const model = this.model.value;
      const preferred = entries.filter(row => /(?:astra|fable)(?:-|$)/.test(row.id))
        .sort((a,b) => b.id.localeCompare(a.id, undefined, {numeric:true}))[0];
      this.model.replaceChildren(...entries.map(row => new Option(row.id, row.id)));
      this.model.value = entries.find(row => row.id === model)?.id || preferred?.id || entries[0]?.id || "";
      this.fillEfforts();
    }

    fillEfforts() {
      const model = this.catalog?.[this.provider.value]?.find(row => row.id === this.model.value);
      const levels = model ? this.levels(model) : [];
      const previous = this.effort.value;
      this.effort.replaceChildren(...levels.map(level => new Option(level, level)));
      this.effort.value = levels.includes(previous) ? previous : levels.includes("high") ? "high" : levels[0] || "";
    }

    // TermDeck's own permission list for the provider; the default is what Agentoon coordinators used before.
    static defaultPermission = {codex: "workspace-write", claude: "accept-edits"};

    fillPermissions(preferred = this.permission.value) {
      const provider = this.provider.value;
      const entries = [...(this.app.agentPermissions?.(provider) || [])];
      if (provider === "claude" && !entries.some(option => option.value === "plan")) {
        entries.push({label: "Read only (plan)", value: "plan"});
      }
      const previous = provider === "claude" ? ({"read-only": "plan", "workspace-write": "accept-edits"}[preferred] || preferred)
        : ({plan: "read-only", "accept-edits": "workspace-write"}[preferred] || preferred);
      this.permission.replaceChildren(...entries.map(entry => new Option(entry.label, entry.value)));
      const values = entries.map(entry => entry.value);
      this.permission.value = values.includes(previous) ? previous
        : values.includes(LaunchPicker.defaultPermission[provider]) ? LaunchPicker.defaultPermission[provider] : values[0] || "";
      this.permission.hidden = !entries.length;
    }

    // Same controls in the create form: start from the catalog and the values the footer shows.
    prepare(catalog, from = null) {
      this.project = window.AT.project;
      this.catalog = JSON.parse(JSON.stringify(catalog || {}));
      this.provider.value = from?.provider.value || (this.catalog.codex?.length ? "codex" : "claude");
      this.populate();
      if (from?.model.value && [...this.model.options].some(option => option.value === from.model.value)) {
        this.model.value = from.model.value;
        this.fillEfforts();
      }
      if (from?.effort.value && [...this.effort.options].some(option => option.value === from.effort.value)) this.effort.value = from.effort.value;
      this.fillPermissions(from?.permission.value || undefined);
      if (!this.model.options.length) void this.discover();
    }

    apply(choice) {
      const [provider, model] = choice.model.split(/:(.*)/s);
      if (this.provider.value !== provider) {
        this.provider.value = provider;
        this.populate();
      }
      if (![...this.model.options].some(option => option.value === model)) this.model.append(new Option(model, model));
      this.model.value = model;
      this.fillEfforts();
      if (![...this.effort.options].some(option => option.value === choice.effort)) this.effort.append(new Option(choice.effort, choice.effort));
      this.effort.value = choice.effort;
      this.fillPermissions(choice.permission);
    }

    choice() {
      if (!this.model.value || !this.effort.value) throw new Error("Choose an available model and effort.");
      const choice = {model: this.provider.value + ":" + this.model.value, effort: this.effort.value};
      if (this.permission.value) choice.permission = this.permission.value;
      return choice;
    }

    placeForLayout() {
      const parent = this.app.touchMobileLayoutEnabled() ? this.wrap : this.footer;
      if (this.controls.parentElement !== parent) parent.append(this.controls);
    }

    show(visible) {
      this.placeForLayout();
      this.controls.hidden = !visible;
    }
  }

  class TaskTranscript {
    static markdownTags = new Set("a blockquote br code del em h1 h2 h3 h4 h5 h6 hr li ol p pre s strong table tbody td th thead tr ul".split(" "));
    scopes = new Map();
    edits = new WeakMap();
    answers = new WeakSet();
    scope = null;
    coder = false;

    constructor(app) { this.app = app; }

    enter(selection, snapshot, entry = null) {
      const native = snapshot?.session;
      const identity = entry ? ["history", entry.key] : native ?
        ["live", native.session_id, native.created_at_est, native.agent_kind] : null;
      const key = identity && JSON.stringify([selection.project, selection.id, snapshot.role, ...identity]);
      this.coder = !!key && snapshot.role === "code" && !entry?.legacy;
      this.scope = null;
      if (key) {
        if (!this.scopes.has(key)) this.scopes.set(key, {collapsed: !this.coder, overrides: new Map()});
        this.scope = this.scopes.get(key);
      }
      this.app.historyEditsCollapsed = this.scope?.collapsed ?? true;
    }

    toggleAll(collapsed) {
      if (!this.scope) return;
      this.scope.collapsed = collapsed;
      this.scope.overrides.clear();
    }

    captureEdits(body) {
      if (!this.coder) return;
      const {collapsed, overrides} = this.scope;
      const defaultOpen = !collapsed;
      for (const node of body.querySelectorAll("details.history-event.edit")) {
        const edit = this.edits.get(node);
        if (edit?.scope !== this.scope) continue;
        if (node.open !== defaultOpen) overrides.set(this.app.historyTurnKey(edit.turn), node.open);
        else if (overrides.size) overrides.delete(this.app.historyTurnKey(edit.turn));
      }
    }

    restoreEdit(turn, node) {
      if (!this.coder || turn.kind !== "edit") return false;
      const {collapsed, overrides} = this.scope;
      const open = overrides.size ? overrides.get(this.app.historyTurnKey(turn)) : undefined;
      node.open = open ?? !collapsed;
      this.edits.set(node, {scope: this.scope, turn});
      return true;
    }

    displayTurns(turns) {
      return this.coder ? turns.map(turn => this.displayTurn(turn)) : turns;
    }

    displayTurn(turn) {
      if (turn.role !== "assistant" || (turn.kind != null && turn.kind !== "message") ||
          turn.phase === "commentary" || (turn.final !== true && turn.phase !== "final_answer") ||
          typeof turn.text !== "string" || !turn.text.trimStart().startsWith("{")) return turn;
      let result;
      try { result = JSON.parse(turn.text); }
      catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
        return turn;
      }
      if (!TaskTranscript.record(result) || typeof result.answer !== "string" || !result.answer.trim() ||
          typeof result.memory !== "string" ||
          !Object.keys(result).every(key => ["answer", "memory", "memory_updates", "package_memory"].includes(key))) return turn;
      if (Object.hasOwn(result, "memory_updates") &&
          (!Array.isArray(result.memory_updates) || !result.memory_updates.every(TaskTranscript.memoryEdit))) return turn;
      if (Object.hasOwn(result, "package_memory") && (!TaskTranscript.record(result.package_memory) ||
          !Object.entries(result.package_memory).every(([key, value]) => key.trim() &&
            typeof value === "string" && value.trim()))) return turn;
      const displayed = {...turn, text: result.answer};
      this.answers.add(displayed);
      return displayed;
    }

    renderAnswer(turn, target) {
      if (!this.coder || !this.answers.has(turn)) return false;
      const parsed = document.createElement("template");
      parsed.innerHTML = this.app.renderMarkdown(turn.text);
      this.copyMarkdown(parsed.content, target);
      return true;
    }

    copyMarkdown(source, target) {
      for (const child of source.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) {
          target.append(document.createTextNode(child.nodeValue));
        } else if (child.namespaceURI === "http://www.w3.org/1999/xhtml" && TaskTranscript.markdownTags.has(child.localName)) {
          const safe = document.createElement(child.localName);
          if (child.localName === "a") {
            const href = child.getAttribute("href")?.trim();
            if (href && /^(https?:\/\/|mailto:)/i.test(href)) safe.setAttribute("href", href);
          }
          this.copyMarkdown(child, safe);
          target.append(safe);
        }
      }
    }

    static record(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }

    static memoryEdit(edit) {
      if (!TaskTranscript.record(edit) || !Object.keys(edit).every(key => ["op", "old", "text"].includes(key)) ||
          !["add", "update", "remove"].includes(edit.op)) return false;
      return [["old", edit.op !== "add"], ["text", edit.op !== "remove"]].every(([key, required]) =>
        required ? typeof edit[key] === "string" && edit[key].trim() && !/[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]/.test(edit[key].trim())
          : edit[key] == null);
    }
  }

  /**
   * Only submissions live here, not history. All matchable rows share a cursor:
   * a new send catches up to the authorized tail before joining, and each
   * occurrence in the next page can retire at most one row.
   */
  class LegacyPending {
    static maxReplayPages = 8;
    static maxPreflightPages = 4;
    cursor = null;
    epoch = null;
    rows = [];

    constructor(app, draftKey, key) {
      this.app = app;
      this.prefix = `agentoon.standalone-pending.${draftKey}:`;
      this.storageKey = this.prefix + key;
      let saved;
      try { saved = JSON.parse(sessionStorage.getItem(this.storageKey) || "null"); }
      catch (_) { return; }
      if (!Array.isArray(saved?.rows)) return;
      this.epoch = typeof saved.epoch === "string" ? saved.epoch : null;
      this.cursor = Number.isSafeInteger(saved.cursor) && this.epoch ? saved.cursor : null;
      this.rows = saved.rows.filter(row => typeof row?.id === "string" && typeof row.text === "string" &&
        ["preparing", "sending", "confirmed", "unconfirmed"].includes(row.state))
        .map(row => ({id: row.id, text: row.text, visible: true, matchable: !!row.matchable && this.cursor !== null,
          state: row.state === "sending" ? "unconfirmed" : row.state}));
    }

    save() {
      try {
        if (this.rows.length) {
          const rows = this.rows.map(({id, text, state, matchable}) => ({id, text, state, matchable}));
          sessionStorage.setItem(this.storageKey, JSON.stringify({rows, cursor: this.cursor, epoch: this.epoch}));
        } else sessionStorage.removeItem(this.storageKey);
      } catch (_) { /* browser storage disabled */ }
    }

    stage(text, visible) {
      const id = crypto.getRandomValues(new Uint32Array(4)).join("-");
      const row = {id, text, visible, state: "preparing", matchable: false};
      this.rows.push(row);
      return row;
    }

    begin(row, entry) {
      if (this.rows.some(other => other.matchable) &&
          (this.epoch !== entry.epoch || this.cursor !== entry.end)) return false;
      this.epoch = entry.epoch;
      this.cursor = entry.end;
      row.matchable = true;
      row.state = "sending";
      this.save();
      return true;
    }

    remove(row) {
      const index = this.rows.indexOf(row);
      if (index >= 0) this.rows.splice(index, 1);
      this.save();
    }

    reset() {
      this.cursor = this.epoch = null;
      for (const row of this.rows) {
        if (!row.matchable) continue;
        row.matchable = false;
        if (row.state !== "sending") {
          row.state = "unconfirmed";
          row.visible = true;
        }
      }
      this.save();
    }

    reconcile(page, after) {
      if (this.epoch !== page.source_epoch || this.cursor !== after || !this.rows.some(row => row.matchable)) return;
      this.cursor = page.end_cursor;
      const matched = [];
      for (const turn of page.turns) {
        if (turn.role !== "user" || (turn.kind && turn.kind !== "message")) continue;
        const text = this.app.historyPromptComparisonText(turn.text);
        const row = this.rows.find(item => item.matchable && this.app.historyPromptComparisonText(item.text) === text);
        if (row) {
          row.matchable = false;
          row.proved = true;
          matched.push(row);
        }
      }
      for (const row of matched) this.remove(row);
      if (!matched.length && page.end_cursor !== after) this.save();
    }

    turns() {
      return this.rows.filter(row => row.visible).map(row => ({role: "user", text: row.text,
        pending_id: row.id, legacy_pending: true,
        pending_delivery_state: row.state === "unconfirmed" ? "unconfirmed" : undefined}));
    }

    recoveryTexts() {
      const texts = this.rows.filter(row => row.state === "unconfirmed").map(row => row.text);
      try {
        for (const key of Object.keys(sessionStorage)) {
          if (!key.startsWith(this.prefix) || key === this.storageKey) continue;
          const saved = JSON.parse(sessionStorage.getItem(key));
          if (!Array.isArray(saved?.rows)) continue;
          texts.push(...saved.rows.filter(row => typeof row?.text === "string" &&
            ["unconfirmed", "sending", "preparing"].includes(row.state)).map(row => row.text));
        }
      } catch (_) { /* browser storage disabled */ }
      return texts;
    }
  }

  class TaskSessions {
    preparingComposer = null;
    draftStore = new TaskDrafts();
    requestNumber = 0;
    pendingRead = null;
    selection = null;
    snapshot = null;
    entry = null;
    transitions = new Set();
    restartTarget = null;
    knownStarted = new Set();
    legacyViews = new Map();

    constructor(at) {
      this.at = at;
      this.app = at.app;
      this.transcript = new TaskTranscript(this.app);
      this.area = this.$("history-area");
      this.notice = document.createElement("div");
      this.notice.className = "at-session-notice";
      this.notice.setAttribute("role", "status");
      this.area.insertBefore(this.notice, this.$("history-body"));
      this.picker = new LaunchPicker(this.app, this.$("history-prompt-footer"), this.$("history-prompt-wrap"));
      this.refreshSelection();
      window.setInterval(() => void this.read(), 3000);
    }

    $(id) { return this.app.$(id); }
    current(target = this.selection) {
      return this.app.activeFileKey == null && !!target && target === this.selection && target.project === this.at.project &&
        target.project === this.app.projectSlug && target.id === this.at.selected;
    }
    path(id, suffix = "") { return `sessions${suffix}?id=${encodeURIComponent(id)}`; }
    get sid() { return this.snapshot?.session?.session_id || null; }
    get draft() { return this.selection && this.draftStore.task(this.selection.project, this.selection.id); }
    get transition() { return this.transitions.has(this.draft?.key) ? this.selection : null; }

    returnFromFile() {
      const app = this.app;
      if (app.fileHistoryOpen) app.deactivateFileHistoryTab();
      app.clearActiveFileGitHunks();
      this.selection = null;
      this.snapshot = null;
      this.entry = null;
      this.clear();
      app.hideFileUnavailable();
      app.hideMediaFileView();
      app.syncMarkdownFileView();
    }

    refreshSelection({leaveHistory = false} = {}) {
      if (this.app.activeFileKey != null) return;
      this.updateHistoryIdentity();
      if (this.current()) {
        if (leaveHistory && this.entry && !this.entry.legacy && this.snapshot?.session) this.showCurrentTask();
        void this.read();
        return;
      }
      this.selection = this.at.selected ? {project: this.at.project, id: this.at.selected} : null;
      this.snapshot = null;
      this.entry = null;
      this.requestNumber++;
      this.app.closeRestartDialog();
      this.clear();
      if (this.selection && this.draft?.openingAttempt && this.draft.openingSnapshot) {
        this.apply(this.draft.openingSnapshot, true);
      } else if (this.selection || this.at.loadingRequests) {
        this.message(this.selection ? "Loading request session…" : "Loading requests…");
        this.notice.classList.add("loading");
      } else this.message(this.at.items.length ? "Select a request." : "");
      void this.read();
    }

    updateHistoryIdentity() {
      const title = this.$("history-title");
      const presentation = window.ATRequestIdentity;
      if (!title || !presentation) return;
      const item = this.at.selected && this.at.item?.(this.at.selected);
      // A surface created again (a new at:ready) takes over the row the previous one built.
      const existing = !this.historyIdentityRow && title.parentElement?.closest(".at-history-title-row");
      if (existing) {
        this.historyIdentityRow = existing;
        this.historyRoleIcon = existing.querySelector(":scope > .at-role-icon");
        this.historyDomain = existing.querySelector(":scope > .at-history-domain");
      }
      if (!this.historyIdentityRow) {
        this.historyIdentityRow = document.createElement("span");
        this.historyIdentityRow.className = "at-history-title-row";
        this.historyRoleIcon = document.createElement("span");
        this.historyRoleIcon.className = "at-role-icon";
        this.historyRoleIcon.setAttribute("role", "img");
        this.historyDomain = document.createElement("span");
        this.historyDomain.className = "at-history-domain";
        title.before(this.historyIdentityRow);
        this.historyIdentityRow.append(this.historyRoleIcon, this.historyDomain, title);
      }
      this.historyRoleIcon.hidden = !item;
      this.historyDomain.hidden = !item;
      if (!item) return;
      const identity = presentation.describe(item);
      presentation.icon(this.historyRoleIcon, identity);
      this.historyDomain.hidden = !identity.scope;
      this.historyDomain.textContent = identity.scope ? identity.scope + " ·" : "";
      this.historyIdentityRow.title = [identity.description, item.title].filter(Boolean).join(" · ");
      this.updateHistoryMeta(this.snapshot);
    }

    static ago(timestamp) {
      const seconds = Math.max(0, Math.round((Date.now() - timestamp) / 1000));
      if (seconds < 60) return "active just now";
      const [value, unit] = seconds < 3600 ? [seconds / 60, "m"] : seconds < 86400 ? [seconds / 3600, "h"] : [seconds / 86400, "d"];
      return `active ${Math.floor(value)}${unit} ago`;
    }

    // Second header line: state · role · model effort · tokens $ · last activity.
    updateHistoryMeta(snapshot = this.snapshot) {
      const group = this.$("history-title-group");
      const presentation = window.ATRequestIdentity;
      if (!group || !presentation) return;
      this.historyMeta ||= group.querySelector(":scope > .at-history-meta");
      if (!this.historyMeta) {
        this.historyMeta = document.createElement("span");
        this.historyMeta.className = "at-history-meta";
        group.append(this.historyMeta);
      }
      const item = this.at.selected && this.at.item?.(this.at.selected);
      const own = item && (!snapshot || snapshot.id === this.at.selected) ? snapshot : null;
      this.historyMeta.hidden = !item;
      if (!item) return;
      const identity = presentation.describe(item);
      const role = presentation.kinds?.[identity.role]?.[1] || "Request";
      const session = own?.session;
      const processing = !!session && this.app.processingStates?.get(session.session_id) === true;
      const notStarted = item.status !== "done" && own?.state === "unbound" && own.fresh === true && !own.replacement;
      const state = item.status === "done" ? "done" : !own ? "" : own.replacement ? (own.fresh ? "starting fresh" : "fork pending")
        : notStarted ? "not started" : own.state === "unbound" ? "no session" : processing ? "working"
        : own.state === "running" ? "idle" : own.state || "";
      this.historyIdentityRow?.classList.toggle("at-not-started", notStarted);
      const model = String(own?.model || item.extra?.agent_model || "").replace(/^[^:]+:/, "");
      const effort = own?.effort || item.extra?.agent_effort || "";
      const id = this.at.selected;
      const usage = this.historyUsage && this.historyUsage.id === id ? this.historyUsage.text : "";
      const latest = this.at.sidebar?.activity?.times?.get(id);
      const text = [state, role, [model, effort].filter(Boolean).join(" "), usage,
        latest && !notStarted ? TaskSessions.ago(latest) : ""].filter(Boolean).join(" · ");
      if (this.historyMeta.textContent !== text) this.historyMeta.textContent = text;
      this.loadHistoryUsage(id);
    }

    loadHistoryUsage(id) {
      const usage = this.at.sidebar?.usage;
      const Usage = window.ATRequestUsage;
      const project = this.at.project;
      if (!usage || !Usage || !project) return;
      const previous = this.historyUsage;
      if (previous?.id === id && previous.project === project && Date.now() - previous.at < 60000) return;
      this.historyUsage = {id, project, at: Date.now(), text: previous?.id === id ? previous.text : ""};
      void usage.get(project, id).then(data => {
        if (this.at.project !== project || this.historyUsage?.id !== id) return;
        this.historyUsage.text = data && !["empty", "unavailable"].includes(data.coverage) ? Usage.summary(data) : "";
        this.updateHistoryMeta(this.snapshot);
      });
    }

    clear() {
      for (const view of this.legacyViews.values()) view.authorizedSelection = null;
      const app = this.app;
      this.transcript.captureEdits(this.$("history-body"));
      this.transcript.enter(null, null);
      app.selectionRevision = (app.selectionRevision || 0) + 1;
      const prior = app.views.get(app.activeId);
      if (prior?.ws) {
        prior.suppressReconnect = true;
        prior.ws.close();
      }
      prior?.container.classList.remove("visible");
      app.closeHistorySendMenu();
      app.closeHistorySlashMenu();
      app.closePromptHistory();
      app.closeHistoryFilterMenu();
      app.syncMobileSidebarIdentity(null);
      this.$("history-thinking-banner").classList.add("hidden");
      this.$("history-model").classList.add("hidden");
      app.disconnectHistoryStream();
      app.saveActiveFileViewState();
      app.lspClient?.deactivate();
      app.activeId = null;
      app.activeFileKey = null;
      app.historyOpen = true;
      app.historyTurns = [];
      app.historyRenderedTurns = [];
      app.historyOpenThinking = new Map();
      app.historyLoaded = false;
      this.$("history-body").replaceChildren();
      app.updateHistoryEditToggle();
      this.$("history-title").textContent = "";
      this.$("history-prompt").value = "";
      this.$("history-queued-items").replaceChildren();
      app.renderHistoryQueue(null);
      app.applyMainLayout();
      this.layout();
    }

    async read(target = this.selection) {
      if (!this.current(target) || this.transition === target) return;
      if (this.pendingRead?.number === this.requestNumber) return this.pendingRead.promise;
      const number = ++this.requestNumber;
      const promise = this.loadSnapshot(target, number);
      this.pendingRead = {number, promise};
      try {
        await promise;
      } finally {
        if (this.pendingRead?.number === number) this.pendingRead = null;
      }
    }

    async loadSnapshot(target, number) {
      try {
        const snapshot = await this.at.api(this.path(target.id));
        if (this.current(target) && number === this.requestNumber) this.apply(snapshot);
      } catch (error) {
        if (!this.current(target) || number !== this.requestNumber) return;
        if (this.entry?.legacy && !this.authorizationError(error)) {
          this.snapshot = {...this.snapshot, legacy_live: false};
          this.layout();
          this.message(error.message, ["Retry", () => void this.read()]);
          return;
        }
        this.snapshot = null;
        this.entry = null;
        this.clear();
        this.message(error.message, ["Retry", () => void this.read()]);
      }
    }

    showCurrentTask() {
      this.entry = null;
      this.apply(this.snapshot, true, false);
    }

    apply(snapshot, force = false, autoHistory = true) {
      const draft = this.draft;
      const draftKey = draft?.key;
      if (draft?.replacement) {
        const [action, token] = draft.replacement.split(":");
        if (snapshot.lifecycle?.token === token) {
          snapshot = {...snapshot, state: "unbound", launchable: true, fresh: action === "renew",
            session: null, binding: null, current_history: null, legacy_history: null, resumable: false,
            replacement: action, previousBinding: snapshot.previousBinding ?? snapshot.binding};
        } else this.draftStore.replaceSession(draft, null);
      }
      if (snapshot.coordinator && snapshot.assigned === true) this.knownStarted.add(draftKey);
      if (snapshot.state === "unbound" && !snapshot.replacement && this.knownStarted.has(draftKey)) {
        snapshot = {...snapshot, state: "unavailable", fresh: false, launchable: false,
          unavailable_reason: "The earlier session of this request is no longer available."};
      }
      const previous = this.snapshot;
      this.updateHistoryMeta(snapshot);
      const changed = force || !previous || this.sid !== (snapshot.session?.session_id ?? null) ||
        (!!snapshot.session && this.app.activeId !== snapshot.session.session_id && this.app.activeFileKey === null) ||
        previous.binding !== snapshot.binding || previous.state !== snapshot.state ||
        previous.coordinator !== snapshot.coordinator || previous.role !== snapshot.role ||
        previous.session?.created_at_est !== snapshot.session?.created_at_est ||
        previous.session?.agent_kind !== snapshot.session?.agent_kind;
      this.snapshot = snapshot;
      if (snapshot.launchable) {
        this.picker.configure(snapshot.catalog);
        if (changed) this.picker.fillPermissions(snapshot.permission || LaunchPicker.defaultPermission[this.picker.provider.value]);
      }
      if (snapshot.legacy_history) {
        const legacy = snapshot.legacy_history;
        if (this.entry?.legacy && !this.entry.legacyCurrent && snapshot.history.some(item => item.key === this.entry.key)) {
          this.layoutLegacy(previous);
          return;
        }
        if (!this.entry?.legacy || this.entry.key !== legacy.key) {
          void this.openHistory(legacy, true);
        } else {
          if (this.entry.pollable && !legacy.pollable) this.entry.finalTail = true;
          this.entry.pollable = legacy.pollable;
          if (legacy.pollable || this.entry.finalTail || !this.entry.loaded) void this.readHistory("tail");
        }
        this.layoutLegacy(previous);
        if (snapshot.error) this.message(snapshot.error);
        else if (snapshot.retirement_pending && !this.entry?.failed && !this.entry?.promptProblem &&
            !this.notice.textContent) this.message("Closing the previous session needs attention. Retry it from the request menu.");
        return;
      }
      if (this.entry && !this.entry.legacy && snapshot.state === "running" && snapshot.session && chatty(snapshot)) {
        this.entry = null;
        force = true;
      }
      if (this.entry) {
        if (this.entry.legacy || !snapshot.history.some(item => item.key === this.entry.key)) {
          this.entry = null;
          this.apply(snapshot, true);
          this.message(snapshot.unavailable_reason || "That history entry is no longer available.");
        } else if (previous?.role !== snapshot.role) {
          void this.openHistory(this.entry);
        }
        return;
      }
      const seeded = snapshot.fresh === true && snapshot.coordinator && snapshot.state === "unbound" &&
        this.draftStore.seed(this.draft, this.at.item());
      if (changed) {
        this.clear();
        const session = snapshot.session;
        if (session) {
          this.transcript.enter(this.selection, snapshot);
          const native = this.app.session(session.session_id);
          if (native) Object.assign(native, session);
          else this.app.sessions.push(session);
          const view = this.app.ensureTranscriptSessionState(session.session_id);
          if (chatty(snapshot)) this.draftStore.bind(view, this.draft);
          this.app.activate(session.session_id, {atTicket: true, history: false, startDormant: false});
        }
        if (!session || snapshot.state !== "running") {
          const entry = snapshot.coordinator ? null : snapshot.history[0];
          if (entry && (autoHistory || !session)) { void this.openHistory(entry); return; }
          this.$("history-title").textContent = this.at.item()?.title || snapshot.id;
        }
      }
      this.layout();
      if ((changed || seeded) && chatty(snapshot)) this.app.showPromptDraft(this.composer());
      if (changed && snapshot.current_history) void this.showDormantHistory(snapshot.current_history, this.selection);
      if (snapshot.session) {
        const session = this.app.session(snapshot.session.session_id);
        if (session) Object.assign(session, snapshot.session);
        this.app.sessionActivityById.set(snapshot.session.session_id, snapshot.session.activity || null);
        this.app.processingStates.set(snapshot.session.session_id, snapshot.session.processing === true);
      }
      this.app.updateHistoryThinkingIndicator();
      if (snapshot.replacement && changed) {
        const title = this.at.item?.(snapshot.id)?.title || "this request";
        this.message(snapshot.fresh
          ? `Start fresh on ${title}: your first message starts a new session without the earlier conversation. ` +
            "The current session is closed then and stays readable under Earlier sessions."
          : `Fork of ${title}: your first message starts it. ` +
            "The current session is closed then and stays readable under Earlier sessions.", ["Cancel", () => {
          if (this.transition) return;
          this.draftStore.replaceSession(draft, null);
          delete draft.openingAttempt;
          delete draft.openingSnapshot;
          this.selection = null;
          this.refreshSelection();
        }]);
      } else if (snapshot.error || snapshot.retirement_pending) {
        this.message(snapshot.error || "The previous session could not be closed and needs attention.",
          ["Retry closing", () => void this.renew(snapshot.id, snapshot)]);
      } else if (snapshot.renew_blocked && snapshot.session) {
        const warning = "An earlier start may have delivered its opening message. This request keeps its current session.";
        if (this.notice.textContent !== warning) this.message(warning);
      } else if (changed) {
        this.message(snapshot.state === "unbound" ? ""
          : ["dormant", "stopped"].includes(snapshot.state) ? "Send a message to resume this conversation."
          : ["busy", "unavailable", "closed"].includes(snapshot.state) ?
            snapshot.unavailable_reason || "No running terminal is available for this request." : "");
      }
      this.renderOpeningAttempt();
      if (!this.preparingComposer && this.canSend(this.sid)) {
        this.flushFirstMessage();
        this.app.dispatchNextMarkdownPrompt(this.composer());
      }
    }

    message(text, action = null) {
      this.notice.classList.remove("loading");
      this.notice.replaceChildren(document.createTextNode(text));
      if (action) this.notice.append(this.button(...action));
      this.notice.hidden = !text && !action;
    }

    layout() {
      const snap = this.snapshot;
      const legacy = !!this.current() && !!this.entry?.legacy;
      const resumable = !legacy && snap?.resumable === true;
      const writable = !!this.current() && (resumable || !!snap?.coordinator && (legacy ? this.legacyWritable() :
        !this.entry && (snap.launchable === true || ["running", "dormant", "stopped"].includes(snap.state))) ||
        !this.entry && chatty(snap) && snap.state === "running");
      this.area.dataset.atLegacy = String(legacy);
      this.area.dataset.atWritable = String(writable);
      this.$("history-prompt").placeholder = snap?.state === "unbound" ? "Message this request to start…" :
        resumable ? "Message to resume this session…" : "Continue session…";
      this.area.dataset.atLive = String(writable && (legacy || snap.state === "running"));
      this.$("history-prompt").disabled = !writable;
      this.$("attach-btn").disabled = !writable;
      this.$("history-btn").disabled = legacy || !writable || snap.state !== "running";
      this.picker.show(writable && snap.state === "unbound" && snap.fresh && snap.lifecycle?.backend !== "standalone");
      this.app.syncHistoryTranscriptStyle();
      if (legacy || !snap?.session || !this.current()) this.app.updateHistoryThinkingIndicator();
    }

    usesSavedTranscriptStyle() {
      return this.current() && !!(this.entry || this.snapshot?.current_history);
    }

    historyProcessing() {
      if (!this.current() || !this.app.historyOpen) return null;
      const attempt = this.draft?.openingAttempt;
      if (!this.entry && !this.sid && attempt?.state === "sending") {
        return {processing: true, since: attempt.startedAt / 1000, activity: null, visibleTail: true};
      }
      if (this.entry) {
        if (!this.legacyWritable() || !this.entry.loaded || this.entry.failed) return null;
        const {legacy_processing, legacy_processing_since, legacy_activity} = this.snapshot;
        const view = this.legacyView();
        return {processing: legacy_processing === true, since: legacy_processing_since, activity: legacy_activity,
          visibleTail: this.entry.turns.at(-1) === this.entry.rendered?.at(-1) && !view.pending.rows.some(row => row.visible)};
      }
      const session = this.app.session(this.app.activeId);
      if (!session || this.snapshot?.state !== "running" || this.sid !== session.session_id ||
          this.snapshot.session.created_at_est !== session.created_at_est ||
          this.snapshot.session.agent_kind !== session.agent_kind || !session.running || session.dormant) return null;
      return {processing: session.processing === true, attention: session.needs_attention === true, since: session.processing_since,
        activity: this.app.sessionActivityById.get(session.session_id),
        visibleTail: this.app.historyTurns.at(-1) === this.app.historyRenderedTurns.at(-1)};
    }

    legacyWritable() {
      return this.current() && this.app.historyOpen && !!this.entry?.legacy && this.entry.pollable &&
        this.snapshot?.legacy_live === true && this.snapshot.legacy_history?.key === this.entry.key;
    }

    legacyView() {
      const entry = this.entry;
      if (!entry?.legacy) return null;
      let view = this.legacyViews.get(entry.key);
      if (!view) {
        view = {sessionId: `standalone:${entry.key}`, legacyKey: entry.key, promptQueue: [],
          pending: new LegacyPending(this.app, this.draft.key, entry.key)};
        this.draftStore.bind(view, this.draft);
        this.legacyViews.set(entry.key, view);
        for (const row of view.pending.rows.filter(item => item.state === "preparing")) {
          this.keepRecovery(this.draft, row.text);
          view.pending.remove(row);
        }
      }
      return view;
    }

    layoutLegacy(previous) {
      this.layout();
      const view = this.legacyWritable() ? this.legacyView() : null;
      if (view) {
        this.app.processingStates.set(view.sessionId, this.snapshot.busy === true);
        if (!previous?.legacy_live || previous.legacy_history?.key !== view.legacyKey) {
          this.showDraft(view);
          this.app.renderHistoryQueue(view);
        }
        if (!this.preparingComposer && view.authorizedSelection === this.selection) this.app.dispatchNextMarkdownPrompt(view);
      } else {
        this.app.renderHistoryQueue(null);
      }
      if (this.entry?.loaded && !this.entry.failed) this.refreshLegacyNotice();
    }

    legacyNotice() {
      if (!this.entry?.legacyCurrent) return "Read-only transcript";
      if (!this.snapshot?.legacy_live) return this.entry?.pollable ?
        "Transcript · the agent's session is not confirmed live" : "Read-only transcript";
      return "";
    }

    refreshLegacyNotice() {
      const entry = this.entry;
      const view = this.legacyView();
      const uncertain = view.pending.rows.some(row => row.state === "unconfirmed");
      const text = this.legacyNotice() || entry.promptProblem ||
        (uncertain ? "Delivery unconfirmed. Check the transcript before trying again." : "") ||
        (this.snapshot.retirement_pending ? "Closing the previous session needs attention. Retry it from the request menu." : "");
      const action = this.legacyWritable() ? this.recoveryAction(view) : null;
      if (this.notice.firstChild?.textContent !== text || this.notice.querySelector("button")?.textContent !== action?.[0]) {
        this.message(text, action);
      }
    }

    composer() {
      if (this.legacyWritable()) return this.legacyView();
      if (this.current() && this.app.historyOpen && this.snapshot?.resumable === true && !this.entry?.legacy) return this.draft;
      if (this.current() && this.app.historyOpen && !this.entry && this.snapshot?.chat === true && this.sid) {
        const view = this.app.sessionInteractionState(this.sid);
        if (this.draftStore.owner(view) !== this.draft) this.draftStore.bind(view, this.draft);
        return view;
      }
      if (!this.current() || !this.snapshot?.coordinator || this.entry || !this.app.historyOpen ||
          (this.snapshot.launchable !== true && !["dormant", "stopped", "running"].includes(this.snapshot.state))) return null;
      if (!this.sid) return this.draft;
      const view = this.app.sessionInteractionState(this.sid);
      if (this.draftStore.owner(view) !== this.draft) this.draftStore.bind(view, this.draft);
      return view;
    }

    persistDraft(view, text) {
      const draft = this.draftStore.owner(view);
      if (!draft) return false;
      const recovered = draft.unshownRestored;
      this.draftStore.write(draft, recovered ? this.draftStore.join(recovered, text) : text, !!recovered);
      if (view !== draft) view.markdownPromptDraft = recovered ? text : draft.markdownPromptDraft;
      return true;
    }

    restoreUnsentDraft(view, text) {
      const draft = this.draftStore.owner(view);
      if (draft) this.draftStore.restore(draft, text);
    }

    showDraft(view) {
      const draft = this.draftStore.owner(view);
      if (!draft || draft !== this.draft || !this.composer()) return;
      const prompt = this.$("history-prompt");
      const text = this.visibleDraft(draft);
      if (prompt.value !== text) prompt.value = text;
      if (view !== draft) view.markdownPromptDraft = text;
      delete draft.unshownRestored;
      this.app.updateHistorySendMenu();
      this.app.resizeHistoryPrompt();
    }

    visibleDraft(draft) {
      return this.draftStore.visible(draft, this.at.item(), this.snapshot?.fresh === true);
    }

    authorizationError(error) {
      return [400, 401, 403, 404, 409, 422].includes(error.status) ||
        /\((?:400|401|403|404|409|422)\):/.test(error.message);
    }

    canActivate(id, options) { return this.current() && !this.entry && this.sid === id && options.atTicket === true; }
    canReadLastPage(id) {
      return !!id && this.current() && !this.entry && this.sid === id && this.snapshot?.state === "running" &&
        this.app.session(id)?.running === true;
    }
    canSend(id) { return this.canReadLastPage(id) && chatty(this.snapshot) && this.transition !== this.selection; }
    writableView(view) {
      if (view?.legacyKey) return this.legacyWritable() && this.entry.key === view.legacyKey && this.composer() === view;
      return this.canSend(view?.sessionId) && this.draftStore.owner(view) === this.draft;
    }

    async mutate(action, fields = {}, target = this.selection, expected = this.snapshot?.binding ?? null) {
      if (!this.current(target) || this.transition || !this.snapshot) return null;
      const draft = this.draft;
      const key = draft.key;
      this.transitions.add(key);
      this.requestNumber++;
      this.layout();
      try {
        const response = await fetch(`/api/at/sessions?project=${encodeURIComponent(target.project)}`, {
          method: "POST", headers: {"Content-Type": "application/json", Accept: "application/json"},
          body: JSON.stringify({id: target.id, action, expected_session_id: expected, ...fields}),
          signal: AbortSignal.timeout(120000),
        });
        const snapshot = await response.json();
        if (!response.ok) {
          throw new Error(typeof snapshot.detail === "string" ? snapshot.detail : `Action refused (${response.status})`);
        }
        if (draft.replacement && snapshot.opening_message_accepted) this.draftStore.replaceSession(draft, null);
        if (this.current(target)) this.apply(snapshot, true);
        return snapshot;
      } catch (error) {
        if (this.current(target)) this.message(error.message + " · request draft kept", ["Reload status", () => void this.read()]);
        throw error;
      } finally {
        this.transitions.delete(key);
        if (this.current(target)) {
          this.layout();
          this.renderOpeningAttempt();
          this.app.renderHistoryMeta();
        } else void this.read();
      }
    }

    async select(id) {
      if (id !== this.at.selected || this.app.activeFileKey != null) this.at.select(id);
      if (this.transition !== this.selection) await this.read();
      return this.current() && this.at.selected === id && this.snapshot;
    }

    async play(id) {
      if (!id) return;
      const prepare = Symbol();
      this.preparingComposer = prepare;
      try {
        if ((!this.current() || id !== this.at.selected || !this.snapshot) && !await this.select(id)) return;
        if (this.preparingComposer !== prepare || !this.snapshot.coordinator ||
            ["unavailable", "closed", "busy"].includes(this.snapshot.state)) return;
        if ((this.entry && !this.entry.legacy) || !this.app.historyOpen) this.showCurrentTask();
        if (this.composer()) this.$("history-prompt").focus();
      } finally {
        if (this.preparingComposer === prepare) this.preparingComposer = null;
      }
    }

    captureDraft(view, text) {
      const draft = this.draftStore.owner(view);
      return draft && {draft, text, revision: draft.revision};
    }

    hasQueuedDraft(view, text) {
      const draft = this.draftStore.owner(view);
      return view.promptQueue.some(item => item.draftSubmission?.draft === draft &&
        item.draftSubmission.revision === draft.revision && item.text === text);
    }

    acceptDraft(submission, reveal = true) {
      const {draft, text, revision} = submission || {};
      if (!draft || draft.revision !== revision || draft.markdownPromptDraft !== text) return false;
      this.draftStore.write(draft, "");
      if (reveal && this.draft === draft && this.current()) this.showDraft(this.composer());
      return true;
    }

    send(options) {
      const view = this.composer();
      if (!view || this.transition) return true;
      if (this.canSend(view.sessionId)) return false;
      const text = this.$("history-prompt").value;
      if (!text.trim()) return true;
      if (view.legacyKey) {
        if (view.promptApiSubmitting || this.hasQueuedDraft(view, text)) return true;
        if (options.queue) {
          view.promptQueueHold = false;
          view.authorizedSelection = this.selection;
          this.app.enqueueHistoryPrompt(view, text);
        } else {
          void this.submitLegacy(view, text);
        }
      } else {
        void this.firstMessage(view, text);
      }
      return true;
    }

    renderOpeningAttempt() {
      const attempt = this.draft?.openingAttempt;
      if (!this.current() || this.entry || this.snapshot?.binding || this.sid || !attempt) return;
      this.app.renderReadOnlyHistory([{role: "user", text: attempt.text, pending_id: "agentoon-opening",
        pending_delivery_state: attempt.state === "failed" ? "unconfirmed" : "sending", legacy_pending: true}], false);
      if (attempt.state === "failed") this.message(`${attempt.error} · message kept`, ["Retry", () => void this.retryOpeningAttempt()]);
      else this.message("Sent — starting agent…");
      this.app.updateHistoryThinkingIndicator();
    }

    retryOpeningAttempt() {
      const attempt = this.draft?.openingAttempt;
      if (!attempt || this.transition || this.snapshot?.binding || this.sid) return;
      const view = this.composer();
      if (view) void this.firstMessage(view, attempt.text);
    }

    async firstMessage(view, text) {
      const target = this.selection;
      const submission = this.captureDraft(view, text);
      const {draft} = submission;
      let opening = false;
      try {
        const resume = this.snapshot.resumable === true;
        const replacement = this.snapshot.replacement;
        const choice = replacement ? {first_message: text, lifecycle_token: this.snapshot.lifecycle.token,
          ...(this.snapshot.fresh && this.snapshot.lifecycle.backend === "desktop" ? this.picker.choice() : {})} :
          resume ? {first_message: text, key: this.entry?.key ?? this.snapshot.history[0]?.key ?? null} :
          this.snapshot.binding ? {} : {...this.picker.choice(), first_message: text};
        opening = !resume && !this.snapshot.binding;
        if (opening) {
          draft.openingSnapshot = this.snapshot;
          draft.openingAttempt = {text, state: "sending", startedAt: Date.now(), error: ""};
          this.acceptDraft(submission);
          this.renderOpeningAttempt();
        }
        const result = await this.mutate(replacement || (resume ? "resume" : "play"), choice, target,
          replacement ? this.snapshot.previousBinding : this.snapshot.binding ?? null);
        if (result?.opening_message_accepted) {
          if (opening) {
            delete draft.openingAttempt;
            delete draft.openingSnapshot;
            if (this.current(target) && this.sid) {
              const id = this.app.stageHistoryPendingPrompt(this.composer(), text);
              this.app.setHistoryPendingPromptDeliveryState(this.sid, id, "awaiting_transcript");
              this.message("");
            }
          } else this.acceptDraft(submission);
          return;
        }
        if (!result?.session?.running) {
          if (opening) throw new Error("The agent did not accept the message");
          return;
        }
        if (opening) { delete draft.openingAttempt; delete draft.openingSnapshot; }
        draft.pendingFirst = {sessionId: result.session.session_id, submission};
        if (this.current(target)) this.flushFirstMessage();
      } catch (error) {
        if (opening && draft.openingAttempt) {
          draft.openingAttempt.state = "failed";
          draft.openingAttempt.error = error.message;
          this.draftStore.restore(draft, text);
          if (this.current() && this.draft === draft) {
            this.showDraft(this.composer());
            this.renderOpeningAttempt();
          }
        } else if (this.current(target)) this.message(error.message + " · request draft kept");
      }
    }

    flushFirstMessage() {
      const draft = this.draft;
      const pending = draft?.pendingFirst;
      if (!pending || !this.canSend(this.sid)) return;
      const view = this.composer();
      if (!view || !this.writableView(view)) return;
      delete draft.pendingFirst;
      if (pending.sessionId !== this.sid) {
        this.message("The request's agent changed before the first message could be queued · draft kept");
        return;
      }
      this.app.enqueueHistoryPrompt(view, pending.submission.text, {draftSubmission: pending.submission});
    }

  }

  class SessionSurface extends TaskSessions {
    dormantHistory = null;

    button(label, callback) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "header-picker-option";
      button.textContent = label;
      button.onclick = callback;
      return button;
    }

    // place(parts) receives the three groups each time the snapshot is read; without it they stay in the node.
    menu(id, place = null) {
      const node = document.createElement("div");
      node.className = "at-session-menu";
      const project = this.at.project;
      const openedFrom = this.selection;
      const update = (snapshot) => {
        if (this.at.project !== project || this.app.projectSlug !== project || this.selection !== openedFrom || snapshot.id !== id) return;
        const group = name => {
          const part = document.createElement("div");
          part.className = "at-session-" + name;
          return part;
        };
        const parts = {lifecycle: group("lifecycle"), native: group("native"), history: group("history")};
        const cap = snapshot.lifecycle;
        if (snapshot.coordinator && cap) this.lifecycleItems(parts.lifecycle, id, snapshot, cap, project, openedFrom);
        if (snapshot.session) this.nativeItems(parts.native, snapshot.session, parts.lifecycle);
        this.historyItems(parts.history, id, snapshot);
        node.replaceChildren(parts.lifecycle, parts.native, parts.history);
        place?.(parts);
      };
      if (this.snapshot?.id === id && this.current()) update(this.snapshot);
      void this.at.api(this.path(id)).then(update, () => node.replaceChildren());
      return node;
    }

    menuButton(label, icon, callback, action = "") {
      const button = this.button(label, callback);
      const glyph = document.createElement("span");
      glyph.className = `codicon codicon-${icon}`;
      glyph.setAttribute("aria-hidden", "true");
      button.prepend(glyph);
      button.setAttribute("aria-label", label);
      if (action) {
        button.dataset.action = action;
        const app = this.app;
        if (typeof app.bindingFor === "function" && typeof app.bindingToDisplay === "function" &&
            typeof app.keybindingDefinitions === "function" && !app.touchMobileLayoutEnabled?.()) {
          const binding = app.bindingFor(action);
          if (binding) button.dataset.shortcut = app.bindingToDisplay(binding);
        }
      }
      return button;
    }

    async menuAction(id, action) {
      const project = this.at.project;
      const selection = this.selection;
      try {
        const snapshot = await this.at.api(this.path(id));
        if (this.at.project !== project || this.app.projectSlug !== project || this.selection !== selection || snapshot.id !== id) return;
        const node = document.createElement("div");
        if (snapshot.coordinator && snapshot.lifecycle) this.lifecycleItems(node, id, snapshot, snapshot.lifecycle, project, selection);
        if (snapshot.session) this.nativeItems(node, snapshot.session);
        const button = [...node.querySelectorAll("button")].find(button => button.dataset.action === action);
        if (!button && action === "at-start-fresh") this.message("Start fresh is not available for this request.");
        if (button?.getAttribute("aria-disabled") === "true") this.message(button.title);
        else button?.click();
      } catch (error) {
        if (this.at.project === project && this.selection === selection) this.message(error.message);
      }
    }

    // Copies, export and unread go in the "Session" submenu; Stop session sits with Restart / Fork / Start fresh.
    nativeItems(node, record, lifecycle = node) {
      const app = this.app;
      const session = {...(app.session(record.session_id) || {}), ...record};
      const name = () => app.titlePresentation?.(session).text || session.title || session.session_id;
      const separator = () => {
        if (node.childElementCount) {
          const line = document.createElement("div");
          line.className = "at-menu-separator";
          node.append(line);
        }
      };
      separator();
      const items = [
        ["Copy session id", "copy", () => app.copyTextToClipboard(session.session_id, "session id copied"), "copy-session-id"],
        ["Copy session name", "copy", () => app.copyTextToClipboard(name(), "session name copied")],
        session.agent_session_id &&
          ["Copy conversation id", "copy", () => app.copyTextToClipboard(session.agent_session_id, "conversation id copied")],
        ["Export session…", "export", () => void app.exportSessionArchive(session)],
      ];
      for (const item of items.filter(Boolean)) node.append(this.menuButton(...item));
      if (app.setSessionUnread) separator();
      if (app.setSessionUnread) node.append(this.menuButton("Mark as unread", "mail", () => app.setSessionUnread(session.session_id, true), "mark-terminal-unread"));
      if (session.running) lifecycle.append(this.menuButton("Stop session", "debug-stop", () => app.stopSession(session.session_id)));
    }

    // Closed sessions of this request, newest first: each opens read-only in the transcript.
    historyItems(node, id, snapshot) {
      for (const entry of (snapshot.history || []).slice(0, 20)) {
        const when = String(entry.closed_at_est || "").replace(/:\d\d$/, "");
        const label = [when ? "Closed " + when : "Earlier session", entry.provider].filter(Boolean).join(" · ");
        const button = this.menuButton(label, "history", () => void this.openEarlier(id, entry.key));
        button.title = entry.title || label;
        node.append(button);
      }
    }

    // The create form's model / effort / permission controls.
    launchControls(container) {
      const picker = new LaunchPicker(this.app, container, container);
      picker.controls.classList.add("at-create-launch");
      picker.prepare(this.picker.catalog, this.picker.model.value ? this.picker : null);
      return picker;
    }

    // One-step create: once the new request's unbound snapshot is read, start it like the first send would.
    async startCreated(id, choice, text) {
      const project = this.at.project;
      const started = Date.now();
      const ready = () => this.snapshot?.id === id && this.current() && !!this.composer();
      while (!ready() && Date.now() - started < 15000 && this.at.project === project && this.at.selected === id) {
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      if (!ready()) return false;
      const view = this.composer();
      if (this.transition || this.snapshot.binding || this.snapshot.state !== "unbound" || this.snapshot.launchable !== true) {
        this.message("Created. Start it from the prompt.");
        return false;
      }
      this.picker.apply(choice);
      this.draftStore.write(this.draft, text);
      this.showDraft(view);
      await this.firstMessage(view, text);
      return true;
    }

    async openEarlier(id, key) {
      const project = this.at.project;
      this.at.returnToTask?.();
      if (this.at.selected !== id) this.at.select(id);
      const started = Date.now();
      while (Date.now() - started < 8000 && this.at.project === project && this.at.selected === id &&
             !(this.snapshot?.id === id && this.current())) {
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      const entry = this.snapshot?.id === id ? this.snapshot.history?.find(item => item.key === key) : null;
      if (entry) await this.openHistory(entry);
    }

    lifecycleItems(node, id, snapshot, cap, project, openedFrom) {
      for (const [label, icon, reason, action, shortcut] of [
        ["Restart with settings…", "debug-restart", cap.restart_reason, () => this.openRestart(id, snapshot, project), "restart-terminal"],
        ...(!cap.retirement_pending && cap.backend === "desktop" ? [
          ["Fork session…", "git-branch", cap.renew_reason, () => this.renew(id, snapshot, project, "fork"), "fork-terminal"],
        ] : []),
        [cap.retirement_pending ? "Retry closing the previous session" : "Start fresh…", "refresh", cap.renew_reason,
          () => this.renew(id, snapshot, project), cap.retirement_pending ? "" : "at-start-fresh"],
      ]) {
        const button = this.menuButton(label, icon, () => {
          if (this.selection === openedFrom && this.at.project === project && !reason && cap.token) void action();
        }, shortcut);
        if (reason || !cap.token) {
          button.setAttribute("aria-disabled", "true");
          button.title = reason || "The request's agent session could not be verified";
          button.setAttribute("aria-description", button.title);
        }
        node.append(button);
      }
    }

    async checkCapability(id, called, project, action, target = null) {
      if (this.at.project !== project || this.app.projectSlug !== project || !called?.token ||
          (target && !this.current(target))) return null;
      if (!target && (id !== this.at.selected || this.app.activeFileKey != null)) this.at.select(id);
      const selection = this.selection;
      if (!this.current(selection) || selection.id !== id || selection.project !== project) return null;
      try {
        const snapshot = await this.at.api(this.path(id));
        if (!this.current(selection)) return null;
        const cap = snapshot.lifecycle;
        if (snapshot.id !== id || !cap || cap.token !== called.token || cap[`${action}_reason`]) {
          this.message(cap?.[`${action}_reason`] || "The request's agent changed. Open the menu again.");
          return null;
        }
        return {selection, cap, binding: snapshot.binding ?? null, snapshot};
      } catch (error) {
        if (this.current(selection)) this.message(error.message);
        return null;
      }
    }

    async openRestart(id, snapshot = this.snapshot, project = this.at.project) {
      const checked = await this.checkCapability(id, snapshot?.lifecycle, project, "restart");
      if (!checked) return;
      const {cap} = checked;
      // Restart is allowed at any time; busy work is interrupted only after the person says so.
      if (cap.restart_warning &&
          !await uiConfirm(`${cap.restart_warning}. Restart anyway? This interrupts the current work.`)) return;
      this.restartTarget = checked;
      this.app.openRestartDialog({session_id: cap.token, title: cap.title, title_user_set: true, agent_kind: cap.provider},
        {fixedSettings: cap.fixed_settings, effectsDisabled: cap.effects_disabled});
    }

    async restart(token, {modelName = "", disableEffects = false} = {}) {
      const target = this.restartTarget;
      if (!target || target.cap.token !== token || !this.current(target.selection)) {
        return "The request or session changed. Reopen Restart with settings.";
      }
      const {id, project} = target.selection;
      const checked = await this.checkCapability(id, target.cap, project, "restart", target.selection);
      if (!checked || this.restartTarget !== target) return "The request's agent changed or can no longer be restarted.";
      const [model, effort, extra] = modelName.trim().split(/\s+/);
      if (model && (!effort || extra)) return "Choose a supported model and reasoning effort.";
      const fields = model ? {model: `${target.cap.provider}:${model}`, effort} : {};
      try {
        await this.mutate("restart", {...fields, lifecycle_token: token, disable_effects: disableEffects},
          target.selection, checked.binding);
        return "";
      } catch (error) { return error.message; }
    }

    async renew(id, snapshot, project = this.at.project, action = "renew") {
      const checked = await this.checkCapability(id, snapshot.lifecycle, project, "renew");
      if (!checked || this.transition) return;
      const {selection, cap} = checked;
      if (cap.retirement_pending) {
        return this.mutate("renew", {lifecycle_token: cap.token, retry_retirement: true}, selection, checked.binding);
      }
      this.entry = null;
      this.requestNumber++;
      this.draftStore.replaceSession(this.draft, action + ":" + cap.token);
      if (action === "renew" && !this.draft.markdownPromptDraft) this.draft.hasDraft = false;
      this.apply(checked.snapshot, true);
      this.$("history-prompt").focus();
    }

    async openHistory(entry, legacy = false) {
      const authorized = legacy ? this.snapshot?.legacy_history?.key === entry.key :
        this.snapshot?.history.some(item => item.key === entry.key);
      if (!this.current() || !authorized) return;
      this.entry = {...entry, legacy: legacy || entry.legacy, legacyCurrent: legacy,
        before: null, turns: [], hasMore: false, loaded: false, end: null, epoch: null};
      this.clear();
      this.transcript.enter(this.selection, this.snapshot, this.entry);
      this.layout();
      if (legacy) this.legacyView();
      await this.readHistory("initial");
    }

    async showDormantHistory(entry, target) {
      try {
        const page = await this.at.api(`${this.path(target.id, "/history")}&key=${encodeURIComponent(entry.key)}`);
        if (!this.current(target) || this.entry || this.snapshot?.current_history?.key !== entry.key) return;
        this.dormantHistory = {key: entry.key, target, turns: page.turns};
        this.renderSavedHistory(false);
      } catch (error) {
        if (this.current(target) && !this.entry && this.snapshot?.current_history?.key === entry.key) this.message(error.message);
      }
    }

    readHistory(mode = "older") {
      const target = this.selection;
      const entry = this.entry;
      if (!entry || !this.current(target)) return;
      if (entry.historyRead) return mode === "older" ? undefined : entry.historyRead;
      if (!entry.loaded) mode = "initial";
      if (mode === "older" && !entry.hasMore) return;
      if (mode === "tail" && !entry.pollable && !entry.finalTail) return;
      entry.historyRead = this.readHistoryPage(target, entry, mode).finally(() => { entry.historyRead = null; });
      return entry.historyRead;
    }

    isShowingHistory(target, entry) { return this.current(target) && this.entry === entry; }

    validLegacyTail(page, after) {
      return Number.isSafeInteger(page.end_cursor) && page.end_cursor >= after &&
        (page.end_cursor > after || !page.turns.length) && page.turns.every(turn => !turn.history_span ||
          (turn.history_span[1] >= after && turn.history_span[2] < page.end_cursor));
    }

    async replayLegacyPending(target, entry, path, page) {
      const pending = this.legacyView().pending;
      if (!pending.rows.some(row => row.matchable) || !Number.isSafeInteger(page.end_cursor)) return true;
      if (pending.epoch !== page.source_epoch || pending.cursor > page.end_cursor) {
        pending.reset();
        return true;
      }
      for (let count = 0; pending.cursor < page.end_cursor && pending.rows.some(row => row.matchable); count++) {
        if (count === LegacyPending.maxReplayPages) {
          pending.reset();
          break;
        }
        const after = pending.cursor;
        const delta = await this.at.api(`${path}&after=${after}`);
        if (!this.isShowingHistory(target, entry)) return false;
        if (delta.reset || delta.source_epoch !== page.source_epoch ||
            !this.validLegacyTail(delta, after) || delta.end_cursor === after) {
          pending.reset();
          break;
        }
        pending.reconcile(delta, after);
      }
      return true;
    }

    async readHistoryPage(target, entry, mode) {
      const finalTail = entry.finalTail;
      if (!entry.loaded) this.message("Loading transcript…");
      try {
        const path = `${this.path(target.id, "/history")}&key=${encodeURIComponent(entry.key)}`;
        const after = entry.end;
        const cursor = mode === "older" ? `&before=${entry.before}` :
          mode === "tail" ? `&after=${after}` : "";
        let page = await this.at.api(path + cursor);
        if (!this.isShowingHistory(target, entry)) return false;
        if (page.reset || (entry.legacy && entry.loaded && page.source_epoch !== entry.epoch)) {
          if (entry.legacy) this.legacyView().pending.reset();
          entry.loaded = false;
          entry.turns = [];
          entry.rendered = null;
          entry.openThinking = new Map();
          entry.before = null;
          entry.end = null;
          entry.epoch = null;
          entry.hasMore = false;
          this.renderSavedHistory(false);
          page = await this.at.api(path);
          if (!this.isShowingHistory(target, entry)) return false;
          mode = "initial";
        }
        if (entry.legacy && (!page.source_epoch || (mode !== "older" && !Number.isSafeInteger(page.end_cursor)))) {
          throw new Error("The authorized transcript is temporarily unreadable");
        }
        if (mode === "older" && page.before != null && (!Number.isSafeInteger(page.before) ||
            page.before < 0 || page.before >= entry.before)) return false;
        if (mode === "tail" && !this.validLegacyTail(page, after)) return false;
        if (mode === "older" && page.turns.some(turn => turn.history_span?.[2] >= entry.before)) return false;
        if (entry.legacy && mode !== "older") {
          const pending = this.legacyView().pending;
          if (mode === "tail" && after === pending.cursor) pending.reconcile(page, after);
          else if (mode === "initial" || pending.cursor < page.end_cursor) {
            if (!await this.replayLegacyPending(target, entry, path, page)) return false;
            if (!this.isShowingHistory(target, entry)) return false;
          }
          entry.moreAppended = page.more_appended === true;
        }
        const preserveScroll = entry.loaded;
        if (mode !== "tail") {
          entry.before = page.before;
          entry.hasMore = page.has_more && page.before != null;
        }
        if (mode !== "older") entry.end = page.end_cursor;
        if (mode === "initial" || (mode === "tail" && finalTail && !page.more_appended)) entry.finalTail = false;
        entry.epoch = page.source_epoch;
        entry.loaded = true;
        this.$("history-title").textContent = entry.title;
        if (mode !== "tail") {
          entry.turns = this.app.joinHistoryBatches(page.turns, entry.turns);
          this.renderSavedHistory(preserveScroll);
        } else if (page.turns.length) {
          entry.turns = this.app.joinHistoryBatches(entry.turns, page.turns);
          this.renderSavedHistory(true, true);
        }
        if (entry.legacy) this.refreshLegacyNotice();
        else if (!preserveScroll || entry.failed) this.message(this.snapshot?.resumable === true ? "" : entry.turns.length ?
          "Read-only transcript" : "No transcript turns found");
        entry.failed = false;
        this.app.updateHistoryThinkingIndicator();
        return true;
      } catch (error) {
        if (this.current(target) && this.entry === entry) {
          entry.failed = true;
          if (entry.legacy && this.authorizationError(error)) {
            this.entry = null;
            this.snapshot = null;
            this.clear();
            this.message("This transcript is no longer available.", ["Retry", () => void this.read()]);
          } else {
            this.message(error.message, ["Retry", () => void this.readHistory(mode)]);
            this.app.updateHistoryThinkingIndicator();
          }
        }
      }
    }

    renderSavedHistory(preserveScroll = true, appendOnly = false) {
      if (!this.current() || !this.app.historyOpen) return false;
      const dormant = this.dormantHistory;
      const saved = this.entry || (dormant?.target === this.selection &&
        dormant.key === this.snapshot?.current_history?.key ? dormant : null);
      if (!saved) return false;
      const body = this.$("history-body");
      this.transcript.captureEdits(body);
      const turns = saved.legacy ? [...saved.turns, ...this.legacyView().pending.turns()] : saved.turns;
      const visible = this.app.filteredHistoryTurns(turns);
      const prior = saved.rendered || [];
      saved.openThinking ??= new Map();
      if (appendOnly && saved.rendered) {
        let unchanged = 0;
        while (unchanged < prior.length && visible[unchanged] &&
            (prior[unchanged] === visible[unchanged] ||
             this.app.historyTurnKey(prior[unchanged]) === this.app.historyTurnKey(visible[unchanged]))) unchanged++;
        if (visible.length === unchanged && prior.length === unchanged) {
          saved.rendered = visible;
          this.app.updateActiveThinkingBlock();
          return true;
        }
        const scroll = this.app.captureHistoryScroll(body, prior);
        const offset = saved.hasMore ? 1 : 0;
        if (unchanged < prior.length && this.app.patchThinkingTail(body.children[unchanged + offset], visible[unchanged])) unchanged++;
        if (unchanged) {
          const nodes = [...body.children].slice(unchanged + offset);
          const disclosure = this.app.captureHistoryDetails(nodes, saved.openThinking);
          for (const node of nodes) node.remove();
          this.app.renderHistoryTurns(visible.slice(unchanged), {append: true, ...disclosure});
          this.app.restoreHistoryScroll(body, scroll, visible, true);
          saved.rendered = visible;
          this.app.updateActiveThinkingBlock();
          return true;
        }
      }
      const disclosure = this.app.captureHistoryDetails(preserveScroll ? body.children : [], saved.openThinking);
      const prefix = saved.hasMore ? this.button("Load older turns", () => void this.readHistory()) : null;
      saved.rendered = visible;
      this.app.renderReadOnlyHistory(turns, preserveScroll, {prefix, visible, ...disclosure});
      this.app.updateActiveThinkingBlock();
      return true;
    }

    attachment(view) {
      if (!view || this.composer() !== view) return null;
      const draft = this.draftStore.owner(view);
      const prompt = this.$("history-prompt");
      return {draft, revision: draft.revision, value: prompt.value, start: prompt.selectionStart, end: prompt.selectionEnd};
    }

    insertAttachment(capture, paths, append) {
      if (!capture || !paths.length) return;
      const {draft, revision} = capture;
      const value = draft.revision === revision ? capture.value :
        this.draft === draft ? this.visibleDraft(draft) : draft.markdownPromptDraft;
      const insertAtEnd = append || draft.revision !== revision;
      const before = value.slice(0, insertAtEnd ? value.length : capture.start);
      const after = insertAtEnd ? "" : value.slice(capture.end);
      const text = paths.map(path => /\s/.test(path) ? `'${path}'` : path).join(" ");
      const prefix = before && !/\s$/.test(before) ? " " : "";
      const suffix = /^\s/.test(after) ? "" : " ";
      this.draftStore.write(draft, before + prefix + text + suffix + after);
      if (this.composer() && this.draft === draft) {
        this.showDraft(this.composer());
        const cursor = before.length + prefix.length + text.length + suffix.length;
        this.$("history-prompt").setSelectionRange(cursor, cursor);
      }
    }

    async legacyBaseline(view, entry, target) {
      if (entry.historyRead) await entry.historyRead;
      for (let page = 0; page < LegacyPending.maxPreflightPages; page++) {
        if (!this.isShowingHistory(target, entry) || !this.writableView(view)) return false;
        if (!await this.readHistory("tail")) return false;
        if (!entry.moreAppended) return this.isShowingHistory(target, entry) && this.writableView(view);
      }
      return false;
    }

    async legacyDelivery(draft, view, text, queued) {
      try {
        const response = await fetch(`/api/at/sessions/legacy-prompt?project=${encodeURIComponent(draft.project)}`, {
          method: "POST", redirect: "error", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({id: draft.id, key: view.legacyKey, text, queued}),
          signal: AbortSignal.timeout(65000),
        });
        if (response.status === 425 && queued) return {state: "deferred"};
        const result = await response.json();
        if (response.ok && result.delivery === "confirmed" && result.prompt_submitted === true) return {state: "confirmed"};
        if (response.ok && result.delivery === "failed" && result.prompt_submitted === false) {
          return {state: "failed", message: "The agent did not accept this message. Check the transcript before trying again."};
        }
        if ([400, 401, 403, 404, 409, 422].includes(response.status) && typeof result.detail === "string") {
          return {state: "failed", message: result.detail};
        }
      } catch (_) { /* delivery is unknown */ }
      return {state: "unconfirmed"};
    }

    async submitLegacy(view, text, options = {}) {
      if (!this.writableView(view) || view.promptApiSubmitting || !text.trim()) return false;
      const draft = this.draftStore.owner(view);
      const entry = this.entry;
      const target = this.selection;
      const queued = options.fromQueue === true;
      const item = options.queueItem;
      const submission = queued ? item?.draftSubmission : this.captureDraft(view, text);
      const pending = view.pending;
      view.promptApiSubmitting = true;
      entry.promptProblem = "";
      const row = pending.stage(text, !queued);
      if (!queued) pending.save();
      const clearedRevision = !queued && this.acceptDraft(submission) ? draft.revision : null;
      if (!queued) {
        this.renderSavedHistory(true, true);
        if (!entry.failed) this.refreshLegacyNotice();
      }
      let result;
      try {
        result = await this.legacyBaseline(view, entry, target) && pending.begin(row, entry)
          ? await this.legacyDelivery(draft, view, text, queued)
          : {state: "failed", message: "No message sent. Refresh the authorized transcript before trying again."};
      } finally {
        view.promptApiSubmitting = false;
      }
      const displayed = this.current() && this.entry?.key === view.legacyKey;
      const proved = result.state !== "deferred" && (row.proved || result.state === "confirmed");
      if (proved || result.state === "unconfirmed") {
        if (!row.proved) {
          row.visible = true;
          row.state = result.state;
          pending.save();
        }
        if (queued && submission?.text === text) this.acceptDraft(submission, displayed);
      } else {
        pending.remove(row);
        if (result.state === "failed" && text !== draft.markdownPromptDraft) {
          if (draft.revision === clearedRevision) {
            this.draftStore.write(draft, text, true);
            if (displayed && this.legacyWritable()) this.showDraft(view);
          } else this.keepRecovery(draft, text);
        }
      }
      if (!proved && result.state !== "deferred") {
        view.authorizedSelection = null;
        view.promptQueueHold = true;
        if (queued) {
          const index = view.promptQueue.indexOf(item);
          if (index >= 0) view.promptQueue.splice(index, 1);
        }
      }
      if (displayed) {
        if (!proved && result.state === "failed") this.entry.promptProblem = result.message;
        this.renderSavedHistory(true, true);
        if (!this.entry.failed || this.entry.promptProblem) this.refreshLegacyNotice();
      }
      return proved;
    }

    keepRecovery(draft, text) {
      if (text === draft.markdownPromptDraft) return;
      const previous = this.draftStore.recovery(draft);
      this.draftStore.saveRecovery(draft, previous ? this.draftStore.join(previous, text) : text);
    }

    recoveryAction(view) {
      const draft = this.draftStore.owner(view);
      const recoverable = () => [...new Set([this.draftStore.recovery(draft), ...view.pending.recoveryTexts()]
        .filter(Boolean))].join("\n\n");
      if (!recoverable()) return null;
      return ["Recover submitted text", () => {
        if (!this.writableView(view)) return;
        const recovered = recoverable();
        if (!recovered) return;
        this.draftStore.write(draft, this.draftStore.join(recovered, this.visibleDraft(draft)), true);
        this.draftStore.saveRecovery(draft, "");
        this.showDraft(view);
        this.refreshLegacyNotice();
      }];
    }

    promptUrl(view) {
      const draft = this.draftStore.owner(view);
      return draft ? `/api/at/sessions/prompt?project=${encodeURIComponent(draft.project)}` : null;
    }

    promptBody(view, text, options) {
      return {id: this.draftStore.owner(view).id, session_id: view.sessionId,
        text, after_bootstrap: options.fromQueue === true};
    }

    promptDeliveryUncertain(view, text, queued) {
      const draft = this.draftStore.owner(view);
      if (!draft) return;
      if (queued) {
        view.promptQueueHold = true;
        const first = view.promptQueue[0];
        if (String(first?.draftText ?? first?.text ?? "") === text) view.promptQueue.shift();
        this.app.persistMarkdownPromptQueue(view);
      }
      if (this.draft === draft && this.current()) this.message("Delivery uncertain. Check the transcript before retrying.");
    }

    promptFailed(view, text, message, queued) {
      const draft = this.draftStore.owner(view);
      if (!draft) return;
      if (!draft.markdownPromptDraft) this.draftStore.write(draft, text);
      else if (draft.markdownPromptDraft !== text) this.draftStore.write(draft, text + "\n\n" + draft.markdownPromptDraft);
      if (queued) {
        view.promptQueueHold = true;
        const first = view.promptQueue[0];
        if (String(first?.draftText ?? first?.text ?? "") === text) view.promptQueue.shift();
        this.app.persistMarkdownPromptQueue(view);
      }
      if (this.draft === draft && this.current()) {
        this.showDraft(this.composer());
        this.message(message);
      }
    }
  }

  window.addEventListener("at:ready", ({detail}) => { detail.sessions = new SessionSurface(detail); });
  for (const event of ["at:data", "at:select"]) {
    window.addEventListener(event, ({detail}) => detail.sessions?.refreshSelection({leaveHistory: event === "at:select"}));
  }
})();
