(() => {
  "use strict";

  if (!document.documentElement.hasAttribute("data-agentoon-desktop")) return;

  class DesktopAddress {
    static #routes = new WeakMap();
    #restoring = false;

    static for(app) {
      if (!this.#routes.has(app)) this.#routes.set(app, new DesktopAddress(app));
      return this.#routes.get(app);
    }

    constructor(app) { this.app = app; }

    get url() { return new URL(location.href); }
    get files() { return /^\/[fg]\//.test(location.pathname); }

    matches(url) {
      const slug = url.pathname.match(/^\/[pfg]\/([^/]+)(?:\/|$)/)?.[1];
      return !!slug && decodeURIComponent(slug) === this.app.projectSlug;
    }

    navigation(path) {
      const current = this.url;
      const target = new URL(path, current);
      if (this.matches(current) && this.matches(target)) {
        this.setIntent(target, current.searchParams.get("task"), current.searchParams.get("focus"));
      }
      return this.path(target);
    }

    setIntent(url, task, focus) {
      this.setParameter(url, "task", task);
      this.setParameter(url, "focus", focus);
    }

    setParameter(url, name, id) {
      if (id === null) {
        if (url.searchParams.has(name)) url.searchParams.delete(name);
      } else if (url.searchParams.get(name) !== id || url.searchParams.getAll(name).length !== 1) {
        url.searchParams.set(name, id);
      }
    }

    path(url) { return url.pathname + url.search + url.hash; }

    remember(state, path = this.path(this.url)) {
      this.app.lastNavJson = JSON.stringify(state);
      this.app.lastNavUrl = path;
      this.app.lastValidNavState = state;
    }

    write(state, path, mode) {
      if (this.#restoring || (mode === "push" && this.app.applyingHistory)) return;
      const unchanged = path === this.path(this.url) && JSON.stringify(state) === JSON.stringify(history.state);
      this.remember(state, path);
      if (!unchanged) {
        if (mode === "push") history.pushState(state, "", path);
        else history.replaceState(state, "", path);
        this.app.rememberDeckAddress(path);
      }
    }

    restore(action) {
      const previous = this.#restoring;
      this.#restoring = true;
      try {
        action();
      } finally {
        this.#restoring = previous;
      }
    }
  }

  class AgentoonDesktop {
    static pollInterval = 3000;
    static requestTimeout = 15000;

    app;
    project;
    items = [];
    domains = [];
    preferences = {};
    selected = null;
    #generation = 0;
    #poll = null;
    #ticketSnapshot = null;
    #errors = new Map();
    #sidebar;
    #error;
    #address;
    #syncingFocus = false;
    #sidebarMount = null;
    #sidebarFocus = null;

    constructor(app) {
      this.app = app;
      this.#address = DesktopAddress.for(app);
      this.project = app.projectSlug || "";
      this.#sidebar = document.createElement("div");
      this.#sidebar.id = "at-sidebar";
      this.#error = document.createElement("div");
      this.#error.id = "at-error";
      this.#error.setAttribute("role", "alert");
      this.#error.hidden = true;
    }

    start() {
      this.mountSidebar();
      this.#address.remember(history.state);
      window.addEventListener("at:drill", (event) => this.#drill(event.detail?.id));
      window.addEventListener("at:select", () => this.rememberRecent(this.selected));
      this.#emit("ready");
      void this.refresh();
      window.setInterval(() => void this.refresh(), AgentoonDesktop.pollInterval);
    }

    static recentLimit = 30;
    #pendingDone = new Map();

    #recentKey() { return `agentoon.recent.${encodeURIComponent(this.project)}`; }

    // Most recently opened requests of this project, newest first: the default selection and ⌘E.
    recent() {
      if (!this.project) return [];
      try {
        const saved = JSON.parse(localStorage.getItem(this.#recentKey()) || "[]");
        return Array.isArray(saved) ? saved.filter(id => typeof id === "string") : [];
      } catch { return []; }
    }

    rememberRecent(id) {
      if (!id || !this.project || !this.item(id)) return;
      const ids = [id, ...this.recent().filter(other => other !== id)].slice(0, AgentoonDesktop.recentLimit);
      try { localStorage.setItem(this.#recentKey(), JSON.stringify(ids)); } catch { /* storage disabled */ }
    }

    // Rows marked done stay done on screen while their writes run; settleDone hands back to the server.
    markPendingDone(ids, note = "") {
      for (const id of ids) this.#pendingDone.set(id, note.trim());
      this.items = this.#withPendingDone(this.items);
      this.#emit("data");
    }

    settleDone(ids) {
      for (const id of ids) this.#pendingDone.delete(id);
      this.#poll?.controller.abort();
      this.#poll = null;
      this.#ticketSnapshot = "";
      void this.refresh();
    }

    #withPendingDone(items) {
      if (!this.#pendingDone.size) return items;
      return items.map(item => this.#pendingDone.has(item.id) && item.status !== "done" ? {
        ...item, status: "done", extra: {...item.extra, status: "done", is_live: false,
          completion_note: this.#pendingDone.get(item.id)},
      } : item);
    }

    get ticketsError() {
      return this.#ticketSnapshot === null ? this.#errors.get("GET tickets") || "" : "";
    }

    mountSidebar() {
      const slot = document.getElementById("session-list");
      if (!slot) return null;
      if (this.#sidebar.parentNode !== slot) {
        slot.replaceChildren(this.#error, this.#sidebar);
      }
      return this.#sidebar;
    }

    item(id = this.selected) {
      return this.items.find((item) => item.id === id);
    }

    get loadingRequests() {
      return !!this.project && this.#ticketSnapshot === null && !this.#errors.has("GET tickets");
    }

    select(id) {
      this.#syncProject();
      const item = this.item(id);
      const url = this.#address.url;
      if (!item || !this.#address.matches(url)) return this.item();
      const leavingFiles = this.#address.files || this.app.activeFileKey != null;
      if (!leavingFiles && item.id === this.selected && url.searchParams.get("task") === item.id) return item;
      const previous = this.selected;
      this.selected = item.id;
      if (leavingFiles) this.#showTaskPane();
      const target = leavingFiles ? new URL(this.app.navUrl({kind: "init"}), url) : url;
      this.#address.setIntent(target, item.id, url.searchParams.get("focus"));
      this.#address.write(leavingFiles ? {kind: "init"} : history.state, this.#address.path(target), "push");
      if (leavingFiles || previous !== item.id) this.#emit("select");
      return item;
    }

    nativeLink(path) { return this.#address.navigation(path); }

    returnToTask() {
      const url = this.#address.url;
      if (!this.#address.matches(url)) return;
      const leavingFiles = this.#address.files || this.app.activeFileKey != null;
      this.#showTaskPane();
      if (!leavingFiles) return;
      const state = {kind: "init"};
      this.#address.write(state, this.app.navUrl(state), "push");
      this.sessions?.refreshSelection();
    }

    restoreAddress(state) {
      this.#syncProject();
      if (!this.#address.matches(this.#address.url)) return;
      const navigation = this.app.parseNavState(state);
      const files = this.#address.files;
      this.#address.remember(state);
      const resumeTask = !files && (this.app.sideView !== "terminals" || this.app.activeFileKey != null);
      this.#address.restore(() => {
        if (!files) this.#showTaskPane();
        else if (navigation?.kind === "file" && !this.app.openFiles.has(navigation.key)) {
          this.app.applyNavState({...navigation, kind: "open-file"});
        } else if (navigation && navigation.kind !== "init") {
          this.app.applyNavState(navigation);
        } else {
          const view = this.#address.url.searchParams.get("view");
          this.app.applyNavState({kind: "files", view: view || (location.pathname.startsWith("/g/") ? "git" : "project")});
        }
      });
      this.#address.remember(state);
      this.#reconcileAddress({resumeTask});
      void this.refresh();
    }

    #showTaskPane() {
      this.#address.restore(() => {
        this.app.setSideView("terminals", false, {syncAddress: false});
        if (this.app.activeFileKey == null) return;
        if (this.sessions?.returnFromFile) this.sessions.returnFromFile();
        else {
          this.#address.remember({kind: "init"});
          this.app.navigateBackFromActiveFile();
        }
      });
    }

    #drill(id) {
      const url = this.#address.url;
      if (this.#syncingFocus || this.app.projectSlug !== this.project || !this.#address.matches(url) ||
          (id !== null && !this.item(id))) return;
      this.#sidebarMount = this.sidebar ?? null;
      this.#sidebarFocus = id;
      this.#address.setParameter(url, "focus", id);
      this.#address.write(history.state, this.#address.path(url), "push");
    }

    #applyFocus(id) {
      const sidebar = this.sidebar;
      if (!sidebar?.drill || (sidebar === this.#sidebarMount && this.#sidebarFocus === id)) return;
      const needsDrill = id !== null || this.#sidebarMount === sidebar;
      this.#sidebarMount = sidebar;
      this.#sidebarFocus = id;
      if (!needsDrill) return;
      this.#syncingFocus = true;
      try {
        sidebar.drill(id);
      } finally {
        this.#syncingFocus = false;
      }
    }

    async api(path, {method = "GET", body} = {}) {
      this.#syncProject();
      return this.#request(path, method, body, this.#generation);
    }

    applyDone(ids, note) {
      this.#poll?.controller.abort();
      this.#poll = null;
      this.#ticketSnapshot = "";
      const done = new Set(ids);
      this.items = this.items.map(item => done.has(item.id) ? {
        ...item, status: "done", extra: {...item.extra, status: "done", is_live: false, completion_note: note.trim()},
      } : item);
      this.#emit("data");
      void this.refresh();
    }

    refresh() {
      this.#syncProject();
      if (!this.project) return Promise.resolve();
      if (this.#poll) return this.#poll.promise;
      const generation = this.#generation;
      const controller = new AbortController();
      const promise = this.#loadTickets(generation, controller.signal).finally(() => {
        if (this.#poll?.controller === controller) this.#poll = null;
      });
      this.#poll = {controller, promise};
      return promise;
    }

    #syncProject() {
      const nativeProject = this.app.projectSlug || "";
      if (nativeProject === this.project) return;
      this.#generation++;
      this.#poll?.controller.abort();
      this.#poll = null;
      this.#ticketSnapshot = null;
      this.project = nativeProject;
      this.items = [];
      this.domains = [];
      this.preferences = {};
      this.#pendingDone.clear();
      this.#errors.clear();
      this.#renderError();
      const previous = this.selected;
      this.selected = null;
      this.#sidebarMount = null;
      this.#sidebarFocus = null;
      this.#emit("data");
      if (previous !== null) this.#emit("select");
    }

    #current(generation) {
      return this.#generation === generation && (this.app.projectSlug || "") === this.project;
    }

    async #loadTickets(generation, signal) {
      try {
        const payload = await this.#request("tickets", "GET", undefined, generation, signal);
        if (signal.aborted || !this.#current(generation) || !this.#address.matches(this.#address.url)) return;
        if (!this.#validTickets(payload)) {
          throw new Error("Invalid ticket data. Check that the desktop tickets plugin matches this version.");
        }
        this.#showError("GET tickets", "");
        const snapshot = JSON.stringify(payload);
        const changed = snapshot !== this.#ticketSnapshot;
        if (changed) {
          this.#ticketSnapshot = snapshot;
          ({items: this.items, domains: this.domains, preferences: this.preferences} = payload);
          this.items = this.#withPendingDone(this.items);
        }
        this.#reconcileAddress({fresh: true, changed});
      } catch (error) {
        if (!signal.aborted && this.#current(generation)) {
          this.#showError("GET tickets", error.message);
          if (this.#ticketSnapshot === null) {
            this.#emit("data");
            this.sessions?.refreshSelection();
          }
        }
      }
    }

    #reconcileAddress({fresh = false, changed = false, resumeTask = false}) {
      const url = this.#address.url;
      if (!this.#address.matches(url)) return;
      const previous = this.selected;
      const taskIntent = url.searchParams.get("task");
      const focus = this.item(url.searchParams.get("focus"))?.id ?? null;
      this.selected = this.item(taskIntent)?.id ?? null;
      if (fresh || taskIntent === null) this.selected ??= focus;
      if (fresh) {
        this.selected ??= this.#defaultTask();
        this.#address.setIntent(url, this.selected, focus);
        this.#address.write(history.state, this.#address.path(url), "replace");
      }
      if (changed) this.#emit("data");
      this.#applyFocus(focus);
      if (previous !== this.selected || (resumeTask && this.selected !== null)) this.#emit("select");
    }

    #defaultTask() {
      const recent = this.recent().find(id => this.item(id));
      if (recent) return recent;
      const roots = this.items.filter(item => !item.parent_id);
      return (roots.find(item => item.status === "in_progress") || roots[0])?.id ?? null;
    }

    #validTickets(payload) {
      return this.#isObject(payload) && Array.isArray(payload.items) &&
        payload.items.every(item => this.#isObject(item) && typeof item.id === "string" && item.id.length) &&
        new Set(payload.items.map(item => item.id)).size === payload.items.length &&
        Array.isArray(payload.domains) && this.#isObject(payload.preferences);
    }

    #isObject(value) {
      if (!value || typeof value !== "object") return false;
      const prototype = Object.getPrototypeOf(value);
      return prototype === Object.prototype || prototype === null;
    }

    async #request(path, method, body, generation, signal = undefined) {
      const key = `${method} ${path}`;
      const doneAction = path === "tickets/done" || path === "tickets/done-preview";
      const timeout = AbortSignal.timeout(path.startsWith("settings/choose") || path === "tickets/stop-all"
        ? 180000 : doneAction ? 45000 : AgentoonDesktop.requestTimeout);
      try {
        if (!this.project) throw new Error("Choose a registered Agentoon project.");
        const url = new URL(`/api/at/${path}`, location.origin);
        if (!url.pathname.startsWith("/api/at/") || url.hash || typeof path !== "string" ||
            /^(\/|[a-z]+:)/i.test(path)) {
          throw new Error("Use a relative Agentoon API path.");
        }
        url.searchParams.set("project", this.project);
        const options = {method, headers: {Accept: "application/json"}, cache: "no-store",
                         signal: signal ? AbortSignal.any([signal, timeout]) : timeout};
        if (body !== undefined) {
          if (!this.#isObject(body)) throw new Error("The request body must be a JSON object.");
          options.headers["Content-Type"] = "application/json";
          options.body = JSON.stringify(body);
        }
        const response = await fetch(url, options);
        const json = response.headers.get("content-type")?.includes("application/json");
        const payload = json ? await response.json() : null;
        if (!response.ok) {
          const detail = typeof payload?.detail === "string" ? payload.detail : payload?.detail?.message;
          const hint = response.status === 404 ? "Check the project and whether the desktop plugin is installed." :
            "Check the desktop server output and retry.";
          throw new Error(`${key} (${response.status}): ${detail || hint}`);
        }
        if (!json && response.status !== 204) throw new Error(`${key}: expected a JSON response. Check the desktop server.`);
        if (!this.#current(generation)) throw new DOMException("Project changed", "AbortError");
        if (key !== "GET tickets") this.#showError(key, "");
        return payload;
      } catch (error) {
        const message = timeout.aborted ? `${key} timed out. Check the desktop server and retry.` :
          error instanceof TypeError && !signal?.aborted ? `${key}: ${error.message}. Check the desktop server and retry.` :
          error.message;
        if (!signal?.aborted && !doneAction && this.#current(generation)) this.#showError(key, message);
        const failure = message === error.message ? error : new Error(message, {cause: error});
        if (path === "tickets/done" && (timeout.aborted || error instanceof TypeError)) failure.unconfirmed = true;
        throw failure;
      }
    }

    #showError(key, message) {
      if (message) this.#errors.set(key, message);
      else this.#errors.delete(key);
      this.#renderError();
    }

    #renderError() {
      const shown = [...this.#errors].filter(([key]) => key !== "GET tickets" || this.#ticketSnapshot !== null);
      this.#error.textContent = shown.map(([, message]) => message).join(" · ");
      this.#error.hidden = !shown.length;
    }

    #emit(name) {
      window.dispatchEvent(new CustomEvent(`at:${name}`, {detail: this}));
    }
  }

  const native = TermdeckApp.prototype;
  native.agentoonDesktop = true;
  const init = native.init;
  native.init = async function (...args) {
    const result = await init.apply(this, args);
    window.AT = new AgentoonDesktop(this);
    window.AT.relabelPage();
    window.AT.start();
    return result;
  };

  native.renderList = function () {
    if (window.AT?.app === this) window.AT.mountSidebar();
  };

  const navigatePanel = native.handleFileModeNavigationClick;
  native.handleFileModeNavigationClick = function (view) {
    const desktop = window.AT;
    if (view !== "terminals" || desktop?.app !== this) return navigatePanel.call(this, view);
    return desktop.returnToTask();
  };

  const navUrl = native.navUrl;
  native.navUrl = function (state) {
    const taskPane = state.kind === "term" ||
      (state.kind === "init" && this.sideView === "terminals" && this.activeFileKey == null);
    const path = taskPane ? this.encodedProjectWorktreePath() : navUrl.call(this, state);
    return DesktopAddress.for(this).navigation(path);
  };

  for (const [method, mode] of [["pushNav", "push"], ["replaceNav", "replace"]]) {
    native[method] = function (state) {
      const navigation = state.kind === "term" ? {kind: "init"} : state;
      const path = this.navUrl(state);
      DesktopAddress.for(this).write(navigation, path, mode);
    };
  }

  const runAction = native.runAction;
  const keybindingDefinitions = native.keybindingDefinitions;
  // TermDeck's project/worktree keys open nothing on the Agentoon page, so they leave the shortcut list too.
  const blockedActions = new Set(["new-group", "restore-last-closed-terminal", "create-terminal-group-from-active",
    "new-project", "new-worktree", "switch-project"]);
  const requestActions = new Map([
    ["new-terminal", "New request"], ["fork-terminal", "Fork request session"],
    ["restart-terminal", "Restart request session with settings"], ["rename-terminal", "Rename request"],
    ["copy-session-id", "Copy request session ID"], ["session-info", "Request info"],
    ["mark-terminal-unread", "Mark request session unread"], ["move-active-to-top", "Move request to top of section"],
    ["open-move-menu", "Open request move/status menu"], ["open-terminal-new-tab", "Open request in new tab"],
    ["close-item", "Mark request done / close file"], ["prev-terminal", "Previous request"],
    ["next-terminal", "Next request"], ["open-terminal-search", "Search requests"], ["recent-terminals", "Recent requests"],
    ["view-terminals", "Requests view"],
    // Agentoon's own actions; ⌥⇧N rather than ⌘⇧N, which Chrome keeps for a new incognito window.
    ["at-new-child", "New child of the selected request"],
    ["at-collapse", "Collapse the selected tree"], ["at-expand", "Expand the selected tree"],
    ["at-collapse-all", "Collapse all trees"], ["at-expand-all", "Expand all trees"],
    ["at-next-question", "Next pending question"], ["at-stop-all", "Stop all running in this tree"],
    ["at-start-fresh", "Start fresh"], ["at-conversation", "Conversation view"],
    ["at-focus-list", "Focus request list"], ["at-next-unread", "Next unread request"],
  ]);
  const agentoonBindings = [
    ["at-new-child", "Alt+Shift+n"], ["at-collapse", "Meta+Alt+ArrowLeft"], ["at-expand", "Meta+Alt+ArrowRight"],
    ["at-collapse-all", "Meta+Alt+Shift+ArrowLeft"], ["at-expand-all", "Meta+Alt+Shift+ArrowRight"],
    ["at-next-question", "Alt+q"], ["at-stop-all", "Meta+Shift+."], ["at-start-fresh", "Meta+Alt+Shift+r"],
    ["at-conversation", "Alt+c"], ["at-focus-list", "Alt+l"], ["at-next-unread", "Alt+Shift+u"],
  ].map(([id, def]) => ({id, def, label: requestActions.get(id), section: "Requests"}));
  // TermDeck's remaining terminal entries act on the raw terminal surface; name them for what they do here.
  const surfaceLabels = new Map([
    ["resync-terminal", "Resync terminal / transcript content"], ["undo-terminal-edit", "Undo terminal composer edit"],
    ["select-terminal-all", "Select all terminal text"], ["focus-prompt", "Focus prompt"],
  ]);
  native.keybindingDefinitions = function () {
    const definitions = keybindingDefinitions.call(this).filter(({id}) => !blockedActions.has(id))
      .map(definition => requestActions.has(definition.id) ? {...definition, label: requestActions.get(definition.id), section: "Requests"}
        : surfaceLabels.has(definition.id) ? {...definition, label: surfaceLabels.get(definition.id), section: "Terminal surface"}
        : definition.section === "Terminal" ? {...definition, section: "Terminal surface"} : definition);
    return this.vscodeMode ? definitions : [...definitions, ...agentoonBindings];
  };
  // Shift turns "." into ">" in event.key; read the physical key so ⌘⇧. matches its definition.
  const eventToBinding = native.eventToBinding;
  native.eventToBinding = function (event) {
    const binding = eventToBinding.call(this, event);
    return this.agentoonDesktop && event.code === "Period" && event.shiftKey ? binding.replace(/[^+]*$/, ".") : binding;
  };
  const tryAppShortcut = native.tryAppShortcut;
  native.tryAppShortcut = function (event) {
    const action = this.bindingMap()[this.eventToBinding(event)];
    if (requestActions.has(action)) {
      if (action === "close-item" && this.activeFileKey != null && !event.target?.closest?.("#at-sidebar, .at-sidebar-popup")) {
        return tryAppShortcut.call(this, event);
      }
      if (action === "view-terminals") return tryAppShortcut.call(this, event);
      return window.AT?.sidebar?.shortcut(event, action) || false;
    }
    return tryAppShortcut.call(this, event);
  };
  native.runAction = function (action, ...args) {
    if (requestActions.has(action) && action !== "view-terminals") {
      if (action === "close-item" && this.activeFileKey != null) return runAction.call(this, action, ...args);
      return window.AT?.sidebar?.shortcut({target: document.activeElement, preventDefault() {}, stopPropagation() {}}, action);
    }
    if (!blockedActions.has(action)) return runAction.call(this, action, ...args);
  };

  // Quick Open and ⌘E list requests instead of the terminals behind them.
  const paintQuickOpenResults = native.paintQuickOpenResults;
  native.paintQuickOpenResults = function (results) {
    const desktop = window.AT;
    if (desktop?.app !== this) return paintQuickOpenResults.call(this, results);
    const query = String(this.$("quick-open-input")?.value || "").trim();
    const recentOnly = this.quickOpenMode === "recent-terminals";
    const rest = results.filter(result => !["Terminals", "Recently opened terminals"].includes(result.kind));
    const requests = /^[>@]/.test(query) ? [] : desktop.quickOpenRequests(query, recentOnly);
    // Requests first; with a ">" query TermDeck lists only commands, so they lead there.
    paintQuickOpenResults.call(this, recentOnly ? requests : [...requests, ...rest]);
    const empty = this.$("quick-open-results")?.querySelector(".file-inspector-empty");
    if (empty) empty.textContent = recentOnly ? "No recent requests." : "No matching requests, files, symbols or commands.";
  };
  const openRecent = native.openRecentTerminalsQuickOpen;
  native.openRecentTerminalsQuickOpen = function () {
    if (window.AT?.app !== this) return openRecent.call(this);
    const open = !this.$("quick-open-backdrop").classList.contains("hidden") && this.quickOpenMode === "recent-terminals";
    if (!open) return openRecent.call(this);
    if (!this.quickOpenResults.length) return;
    this.quickOpenSelection = (this.quickOpenSelection + 1) % this.quickOpenResults.length;
    this.updateQuickOpenSelection();
  };
  AgentoonDesktop.prototype.quickOpenRequests = function (query, recentOnly) {
    const identity = window.ATRequestIdentity;
    const terms = query.toLocaleLowerCase().split(/\s+/).filter(Boolean);
    const results = [];
    const seen = new Set();
    const add = (item, kind) => {
      if (!item || seen.has(item.id)) return;
      const scope = identity?.describe(item).scope || "";
      const text = [scope, item.title, item.id].join(" ").toLocaleLowerCase();
      if (!terms.every(term => text.includes(term))) return;
      seen.add(item.id);
      results.push({kind, title: [scope.split(", ").map(path => path.split("/").at(-1)).join(", "), item.title]
        .filter(Boolean).join(" · "), detail: scope || item.id, icon: item.status === "done" ? "pass" : "tasklist",
        run: () => { this.select(item.id); this.sidebar?.focusSelection?.(); }});
    };
    for (const id of this.recent()) add(this.item(id), "Recent requests");
    if (!recentOnly) {
      for (const item of this.items) if (item.status !== "done") add(item, "Requests");
      for (const item of this.items) add(item, "Done requests");
    }
    return results;
  };

  // A failed unread clear is retried on every redraw; back off instead of hammering the server.
  const unreadBackoff = new Map();
  const queueProjectResourceRequest = native.queueProjectResourceRequest;
  native.queueProjectResourceRequest = function (stateKey, path, method, body = null, options = {}) {
    if (!this.agentoonDesktop || path !== "/api/session-unread") {
      return queueProjectResourceRequest.call(this, stateKey, path, method, body, options);
    }
    const key = JSON.stringify([stateKey, body?.session_ids, body?.unread]);
    const previous = unreadBackoff.get(key);
    if (previous && Date.now() < previous.until) return undefined;
    return queueProjectResourceRequest.call(this, stateKey, path, method, body, {...options, silent: options.silent || !!previous,
      onSaved: result => { unreadBackoff.delete(key); options.onSaved?.(result); },
      onFailed: error => {
        const delay = Math.min(60000, (previous?.delay || 500) * 2);
        unreadBackoff.set(key, {until: Date.now() + delay, delay});
        options.onFailed?.(error);
      }});
  };

  // Words: TermDeck's labels name terminals where Agentoon shows requests.
  const relabel = (id, label) => {
    const node = document.getElementById(id);
    if (!node) return;
    node.title = label;
    node.setAttribute("aria-label", label);
  };
  const applyMainLayout = native.applyMainLayout;
  native.applyMainLayout = function (...args) {
    const result = applyMainLayout.apply(this, args);
    if (this.agentoonDesktop && this.activeFileKey == null) {
      relabel("reveal-session-btn", "Show this request in the list");
      relabel("attach-btn", this.historyOpen ? "Attach a file or image: inserts its path into the prompt"
        : "Attach a file or image to the terminal");
    }
    return result;
  };
  const updateActiveTerminalAge = native.updateActiveTerminalAge;
  native.updateActiveTerminalAge = function (...args) {
    const result = updateActiveTerminalAge.apply(this, args);
    const age = this.agentoonDesktop && document.getElementById("terminal-age");
    if (age?.title) age.title = age.title.replace("Last terminal activity", "Last activity");
    return result;
  };
  const revealInSidebar = native.revealAndFocusActiveTerminalInSidebar;
  native.revealAndFocusActiveTerminalInSidebar = function (...args) {
    const desktop = window.AT;
    if (desktop?.app !== this) return revealInSidebar.apply(this, args);
    desktop.returnToTask();
    desktop.sidebar?.focusSelection?.(true);
  };
  const openRestartDialog = native.openRestartDialog;
  native.openRestartDialog = function (...args) {
    const result = openRestartDialog.apply(this, args);
    if (this.agentoonDesktop) {
      const title = document.querySelector("#restart-modal > .modal-title");
      if (title) title.textContent = "Restart session with settings";
      const help = document.getElementById("restart-modal-model-help");
      if (help?.textContent === "Leave blank to restart on the model the command already names.") {
        help.textContent = "Leave blank to keep the current model.";
      }
    }
    return result;
  };
  AgentoonDesktop.prototype.relabelPage = function () {
    relabel("view-terminals", "Requests");
    relabel("keys-btn", "Keyboard shortcuts");
    const quickOpen = document.getElementById("quick-open-input");
    if (quickOpen) quickOpen.placeholder = "Open request, file, symbol, or command…";
  };
  for (const method of ["openModal", "createSessionFromModal", "createTerminalGroup",
                        "chooseSessionArchive", "importSessionArchive"]) {
    native[method] = function () {};
  }
  native.canForkSession = () => false;
  native.buildRemoteAccessRow = native.buildLanAccessRow = () => document.createDocumentFragment();
})();
