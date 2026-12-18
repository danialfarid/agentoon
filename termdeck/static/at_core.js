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
      this.#emit("ready");
      void this.refresh();
      window.setInterval(() => void this.refresh(), AgentoonDesktop.pollInterval);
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
        if (!this.#current(generation) || !this.#address.matches(this.#address.url)) return;
        if (!this.#validTickets(payload)) {
          throw new Error("Invalid ticket data. Check that the desktop tickets plugin matches this version.");
        }
        this.#showError("GET tickets", "");
        const snapshot = JSON.stringify(payload);
        const changed = snapshot !== this.#ticketSnapshot;
        if (changed) {
          this.#ticketSnapshot = snapshot;
          ({items: this.items, domains: this.domains, preferences: this.preferences} = payload);
        }
        this.#reconcileAddress({fresh: true, changed});
      } catch (error) {
        if (!signal.aborted && this.#current(generation)) this.#showError("GET tickets", error.message);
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
      const timeout = AbortSignal.timeout(path.startsWith("settings/choose") ? 180000 : AgentoonDesktop.requestTimeout);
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
        if (!signal?.aborted && this.#current(generation)) this.#showError(key, message);
        throw message === error.message ? error : new Error(message, {cause: error});
      }
    }

    #showError(key, message) {
      if (message) this.#errors.set(key, message);
      else this.#errors.delete(key);
      this.#renderError();
    }

    #renderError() {
      this.#error.textContent = [...this.#errors.values()].join(" · ");
      this.#error.hidden = !this.#errors.size;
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
  const blockedActions = new Set(["new-terminal", "fork-terminal", "new-group", "restore-last-closed-terminal"]);
  native.keybindingDefinitions = function () {
    return keybindingDefinitions.call(this).filter(({id}) => !blockedActions.has(id));
  };
  native.runAction = function (action, ...args) {
    if (!blockedActions.has(action)) return runAction.call(this, action, ...args);
  };
  for (const method of ["openModal", "createSessionFromModal", "createTerminalGroup",
                        "chooseSessionArchive", "importSessionArchive"]) {
    native[method] = function () {};
  }
  native.canForkSession = () => false;
  native.checkForUpdates = async () => ({update_available: false});
  native.buildRemoteAccessRow = native.buildLanAccessRow = () => document.createDocumentFragment();
})();
