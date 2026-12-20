(() => {
  "use strict";

  class TaskTree {
    static managed(item) {
      return item.extra?.execution_only || ["code", "reader", "ops", "ux", "browser"].includes(item.extra?.kind ?? item.kind);
    }

    static active(item, own) {
      const {status, extra} = item;
      if (status === "done" || extra?.status === "done") return false;
      if (extra?.is_live) return true;
      if ([extra?.progress, own?.progress, own?.status].some(TaskActivity.inactive)) return false;
      if (extra?.agent_terminal && own?.termdeck_session_id && extra.agent_terminal !== own.termdeck_session_id) return false;
      if (extra?.status === "pending") return !!own?.termdeck_session_id;
      if (TaskActivity.inactive(status) || TaskActivity.inactive(extra?.status)) return false;
      return [status, extra?.status].some(value => ["in_progress", "active", "running", "live"].includes(value));
    }

    static matches(item, domain) {
      const scopes = [...(item.extra?.packages || []), item.extra?.owner];
      return domain === "." || scopes.some(scope => scope === domain || scope?.startsWith(domain + "/"));
    }

    constructor(view, polling) {
      const {at, domain, active, pending} = view;
      this.items = new Map(at.items.map(item => [item.id, item]));
      this.order = [...new Set([...(pending || at.preferences.order || []), ...this.items.keys()])]
        .filter(id => this.items.has(id));
      this.children = new Map();
      this.parents = new Map();
      this.visible = new Set();
      this.working = new Set();
      this.activity = new TaskActivity(this.items, view.observed);
      this.keepOpen = new Set();
      this.query = view.search.value.trim().toLowerCase();
      view.requestSearch.sync(this.query);
      const eligible = new Set(at.items.filter(item => view.focus || TaskTree.managed(item)
        || TaskTree.matches(item, domain)).map(item => item.id));
      for (const id of this.order) {
        const item = this.items.get(id);
        if (this.activity.active.has(id)) this.markPath(id, this.working);
        if (!eligible.has(id)) continue;
        const parent = eligible.has(item.parent_id) ? item.parent_id : null;
        if (!parent && TaskTree.managed(item)) continue;
        this.parents.set(id, parent);
      }
      for (const id of eligible) {
        const item = this.items.get(id);
        const row = polling ? view.rows.get(id) : null;
        if (row?.node.isConnected) {
          const editing = row.creator.childElementCount ||
            (item.status !== "done" && row.row.contains(document.activeElement));
          if (editing) this.markPath(id, this.visible);
          if (!this.query && editing) this.markPath(id, this.keepOpen);
        }
        if (active && !this.working.has(id)) continue;
        if (this.query && !view.requestSearch.matches(item, this.query)) continue;
        this.markPath(id, this.visible);
      }
      for (const [id, parent] of this.parents) {
        if (!this.visible.has(id)) continue;
        const group = this.branch(parent);
        const item = this.items.get(id);
        group[this.partition(item)].push(item);
        this.children.set(parent, group);
      }
    }

    markPath(id, marked) {
      while (this.items.has(id) && !marked.has(id)) {
        marked.add(id);
        id = this.items.get(id).parent_id;
      }
    }

    branch(id) {
      return this.children.get(id) || {open: [], backlog: [], done: []};
    }

    partition(item) {
      if (item.status === "done") return "done";
      if (this.working.has(item.id)) return "open";
      return item.status === "backlog" ? "backlog" : "open";
    }

    blockedReason(item) {
      const {id, status, extra} = item;
      if (status !== "blocked" || (extra?.status === "pending" && this.activity.work.has(id))) return "";
      const dependencies = Array.isArray(extra?.dependencies) && extra.dependencies.length
        ? extra.dependencies : (item.depends_on || "").split(",");
      const names = [];
      for (const dependency of dependencies) {
        const key = dependency.trim();
        if (!key || key === id) continue;
        const task = this.items.get(key);
        if (task?.status !== "done") names.push(task?.title || key);
      }
      const reason = [extra?.blocked_reason ? "Blocked: " + extra.blocked_reason : "",
        names.length ? "Blocked by: " + names.join(", ") : ""].filter(Boolean).join(" · ") || "Blocked";
      return extra?.pending_follow_up ? reason + " · pending follow-up" : reason;
    }

    siblings(source, target) {
      return source.parent_id === target.parent_id && this.partition(source) === this.partition(target);
    }

    reorder(source, target, after) {
      if (!this.siblings(source, target)) return null;
      const group = this.branch(this.parents.get(source.id));
      const siblings = group[this.partition(source)];
      const slots = new Set(siblings.filter(item => this.siblings(source, item)).map(item => item.id));
      if (!slots.has(target.id) || !slots.has(source.id)) return null;
      const ids = [...slots].filter(id => id !== source.id);
      ids.splice(ids.indexOf(target.id) + Number(after), 0, source.id);
      let index = 0;
      return this.order.map(id => slots.has(id) ? ids[index++] : id);
    }
  }

  class UI {
    static element(tag, className = "", text = "") {
      const node = document.createElement(tag);
      node.className = className;
      node.textContent = text;
      return node;
    }

    static icon(name) {
      const icon = this.element("span", "codicon codicon-" + name);
      icon.setAttribute("aria-hidden", "true");
      return icon;
    }

    static button(label, icon, action, className = "at-icon") {
      const button = this.element("button", className);
      button.type = "button";
      button.title = label;
      button.setAttribute("aria-label", label);
      if (icon) button.append(this.icon(icon));
      button.onclick = event => {
        event.stopPropagation();
        action(event);
      };
      return button;
    }

    static search(label) {
      const box = this.element("label", "header-picker-search");
      const input = this.element("input");
      input.type = "search";
      input.placeholder = label;
      input.setAttribute("aria-label", label);
      box.append(this.icon("search"), input);
      return box;
    }

    static mount(id) {
      const node = document.getElementById(id) || this.element("div");
      node.id = id;
      return node;
    }

    static reconcile(container, nodes) {
      const keep = new Set(nodes);
      for (const child of [...container.children]) if (!keep.has(child)) child.remove();
      nodes.forEach((node, i) => {
        const before = container.children[i] || null;
        if (before !== node) container.insertBefore(node, before);
      });
    }
  }

  class RequestUsage {
    static ttl = 15000;
    static count(value) { return Number.isFinite(value) ? value.toLocaleString() : "—"; }
    static compact(value) {
      return Number.isFinite(value) ? new Intl.NumberFormat(undefined, {notation: "compact", maximumFractionDigits: 1}).format(value) : "—";
    }
    static cost(value) {
      if (!Number.isFinite(value)) return "Unavailable";
      if (value > 0 && value < .0001) return "<$0.0001";
      return value.toLocaleString("en-US", {style: "currency", currency: "USD", maximumFractionDigits: value < 1 ? 4 : 2});
    }

    constructor() { this.entries = new Map(); }

    get(project, id) {
      const key = JSON.stringify([project, id]);
      const now = Date.now();
      const previous = this.entries.get(key);
      if (previous && previous.expires > now) return previous.promise;
      for (const [cachedKey, entry] of this.entries) if (entry.expires <= now) this.entries.delete(cachedKey);
      const entry = {expires: Infinity};
      const query = new URLSearchParams({project, id});
      entry.promise = fetch(`/api/at/request-usage?${query}`, {
        headers: {Accept: "application/json"}, cache: "no-store", signal: AbortSignal.timeout(15000),
      }).then(async response => {
        if (!response.ok) throw new Error("Usage unavailable");
        const data = await response.json();
        if (data?.id !== id || !Array.isArray(data.models)) throw new Error("Usage unavailable");
        if (!["empty", "unavailable"].includes(data.coverage) && !Number.isFinite(data.total_tokens)) throw new Error("Usage unavailable");
        return data;
      }).catch(() => null).then(data => {
        entry.expires = Date.now() + (data ? RequestUsage.ttl : 3000);
        return data;
      });
      this.entries.set(key, entry);
      return entry.promise;
    }

    static summary(data) {
      if (!data || data.coverage === "unavailable") return "Usage unavailable";
      if (data.coverage === "empty") return "No recorded usage";
      const prefix = data.coverage === "partial" ? "Partial · " : "";
      const value = data.cost_usd;
      const cost = !Number.isFinite(value) ? "Cost n/a" : value > 0 && value < .0001 ? "<$.0001"
        : "$" + value.toFixed(value > 0 && value < .01 ? 4 : 2).replace(/^0(?=\.)/, "");
      return `${prefix}${this.compact(data.total_tokens)} ${cost}`;
    }

    static breakdown(data) {
      const body = UI.element("div", "at-request-usage-details");
      if (!data || data.coverage === "unavailable") {
        body.textContent = data ? "Usage unavailable for this request." : "Usage unavailable. Reopen Info to retry.";
        return body;
      }
      if (data.coverage === "empty") {
        body.textContent = "No recorded usage for this request.";
        return body;
      }
      if (data.coverage === "partial") body.append(UI.element("p", "at-request-usage-coverage", "Partial coverage. Totals and estimates reflect available session records."));
      else if (data.coverage === "complete") body.append(UI.element("p", "at-request-usage-note", "Complete coverage."));
      const table = UI.element("table", "at-request-usage-table");
      const header = table.createTHead().insertRow();
      for (const label of ["Model", "Input", "Cached input", "Output", "Total", "Est. USD"]) {
        const cell = UI.element("th", "", label);
        cell.scope = "col";
        header.append(cell);
      }
      const rows = table.createTBody();
      for (const model of [...data.models, {...data, model: "Total"}]) {
        const row = rows.insertRow();
        const label = UI.element("th", "", model.model || "Unknown model");
        label.scope = "row";
        row.append(label);
        for (const value of [model.input_tokens, model.cached_input_tokens, model.output_tokens, model.total_tokens]) {
          row.insertCell().textContent = this.count(value);
        }
        row.insertCell().textContent = this.cost(model.cost_usd);
      }
      const scroll = UI.element("div", "at-request-usage-scroll");
      scroll.append(table);
      body.append(scroll, UI.element("p", "at-request-usage-note", "Input includes cached input. Total = input + output. Estimated USD across this request’s sessions."));
      return body;
    }
  }

  class SidebarPopup {
    constructor(view) {
      this.view = view;
      this.resize = new ResizeObserver(() => this.position());
      document.addEventListener("pointerdown", event => {
        if (!this.panel?.contains(event.target) && !this.anchor?.contains(event.target)) this.close();
      }, true);
      window.addEventListener("resize", () => this.position());
    }

    close(restore = false) {
      if (!this.panel) return;
      this.terminalObserver?.disconnect();
      this.terminalObserver = null;
      this.terminalMenu = this.historyMenu = this.sessionHost = null;
      this.taskRow = null;
      this.moveMenu = null;
      this.submenu?.close();
      this.resize.disconnect();
      this.panel.remove();
      this.panel = null;
      this.anchor.setAttribute("aria-expanded", "false");
      if (restore) this.anchor.focus({preventScroll: true});
      this.anchor = null;
    }

    position() {
      if (!this.panel) return;
      const bounds = this.panel.getBoundingClientRect();
      const left = this.anchor === this.view.projectAdd ? this.anchor.getBoundingClientRect().right - bounds.width : this.x;
      this.panel.style.left = Math.max(6, Math.min(left, innerWidth - bounds.width - 6)) + "px";
      this.panel.style.top = Math.max(6, Math.min(this.y, innerHeight - bounds.height - 6)) + "px";
      this.submenu?.position();
    }

    open(anchor, event) {
      const toggle = anchor === this.anchor && !event;
      this.close();
      if (toggle) return null;
      this.view.at.app?.closeHeaderPickers?.();
      this.anchor = anchor;
      this.anchor.setAttribute("aria-expanded", "true");
      const rect = anchor.getBoundingClientRect();
      this.x = event?.clientX ?? rect.left;
      this.y = event?.clientY ?? rect.bottom + 3;
      this.panel = UI.element("div", "at-sidebar-popup header-picker-menu");
      this.panel.onkeydown = key => this.keydown(key);
      document.body.append(this.panel);
      this.resize.observe(this.panel);
      return this.panel;
    }

    keydown(event) {
      event.stopPropagation();
      if (this.view.shortcut(event)) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const nested = event.target.closest(".context-submenu-menu");
      const buttons = [...(nested || this.panel).querySelectorAll("button:enabled")]
        .filter(button => button.closest(".context-submenu-menu") === nested && button.getClientRects().length && button.getAttribute("aria-disabled") !== "true");
      const index = buttons.indexOf(document.activeElement);
      const trigger = event.target.closest(".context-submenu > button");
      if (event.key === "ArrowRight" && trigger) trigger.click();
      else if (["Escape", "ArrowLeft"].includes(event.key) && this.submenu) this.submenu.close(true);
      else if (event.key === "Escape") this.close(true);
      else if (event.key === "ArrowDown") (buttons[index + 1] || buttons[0])?.focus();
      else if (event.key === "ArrowUp") (buttons[index - 1] || this.panel.querySelector("input") || buttons.at(-1))?.focus();
      else if (event.key === "Enter" && event.target.matches("input")) buttons[0]?.click();
      else if (event.key === "Tab") return this.close(true);
      else return;
      event.preventDefault();
      if (!nested && this.submenu && this.submenu.trigger !== document.activeElement &&
          !this.submenu.menu.contains(document.activeElement)) this.submenu.close();
    }

    domains(anchor) {
      const panel = this.open(anchor);
      if (!panel) return;
      const box = UI.search("Find domain");
      const list = UI.element("div", "header-picker-list");
      const input = box.querySelector("input");
      panel.append(box, list);
      input.oninput = () => {
        const query = input.value.trim().toLowerCase();
        list.replaceChildren();
        for (const domain of new Set([".", ...this.view.at.domains])) {
          const label = domain === "." ? "All domains" : domain;
          if (!label.toLowerCase().includes(query)) continue;
          const option = UI.button(label, null, () => {
            this.close(true);
            this.view.chooseDomain(domain);
          }, "header-picker-option");
          const selected = domain === this.view.domain;
          option.classList.toggle("selected", selected);
          option.append(selected ? UI.icon("check") : UI.element("span", "header-picker-option-check"),
            UI.element("span", "header-picker-option-label", label));
          list.append(option);
        }
        if (!list.children.length) list.append(UI.element("div", "header-picker-empty", "No domains found"));
        this.position();
      };
      input.oninput();
      input.focus();
    }

    adds(anchor) {
      if (!this.open(anchor)) return;
      this.panel.classList.add("at-task-menu", "at-add-menu");
      const settings = this.view.at.settings;
      this.option("Add project…", "repo", () => settings?.add?.("project"));
      const domain = this.option("Add domain…", "folder", () => settings?.add?.("domain"));
      domain.disabled = !this.view.project;
      this.position();
      this.panel.querySelector("button:enabled")?.focus({preventScroll: true});
    }

    task(row, event) {
      const {id, item, more} = row;
      const {app, tickets} = this.view.at;
      const panel = this.open(more, event);
      if (!panel) return;
      panel.classList.add("at-task-menu");
      this.taskRow = row;
      if (!this.view.picked.has(id)) this.view.clearPicked();
      const ids = this.view.targetIds(row);
      const open = item.status !== "done";
      const interactive = item.extra?.interactive !== false;
      const writable = this.view.writable();
      if (ids.length > 1) {
        panel.append(UI.element("div", "at-request-info", `${ids.length} requests selected`));
        if (writable && tickets?.markDone) this.option("Mark selected done…", "check", () => tickets.markDone(ids), this.panel, "close-item");
        this.option("Clear selection", "close", () => this.view.clearPicked());
        this.position();
        panel.querySelector("button:enabled")?.focus({preventScroll: true});
        return;
      }
      if (row.kind.isConnected) panel.append(UI.element("div", "at-request-info", row.kind.title));
      this.option("Request info", "info", () => this.view.showInfo(row), panel, "session-info");
      this.option("Open in new tab", "link-external", () => this.view.openTab(id), panel, "open-terminal-new-tab");
      this.option("Copy request ID", "copy", () => app?.copyTextToClipboard?.(id, "Request ID copied"));
      if (writable && open) {
        this.separator();
        if (interactive && tickets?.create) this.option("New child request", "add", () => this.view.create(id, row.creator));
        if (this.view.canRename(row)) this.option("Rename request…", "edit", () => this.view.rename(row), panel, "rename-terminal");
        // Estimates belong to scheduling: offered only while "Show task scheduling" is on.
        if (tickets?.edit && !this.view.statsHidden) this.option("Edit estimates…", "calendar", () => tickets.edit(id, more));
        if (tickets?.status || this.view.canMove(row)) {
          this.moveMenu = new TaskSubmenu(this, "Move / status", "arrow-swap", () => this.statusOptions(row), "open-move-menu");
        }
        if (tickets?.markDone) this.option("Mark done", "check", () => tickets.markDone(id), panel, "close-item");
      }
      this.terminal(id);
      const running = this.view.runningIn(id);
      if (writable && tickets?.stopAll && running.length) {
        this.separator();
        const stop = this.option(`Stop ${running.length} running…`, "debug-stop", () => tickets.stopAll(id, running), panel, "at-stop-all");
        stop.title = "Stop the running sessions of this request and its children. Their history and status stay.";
        stop.classList.add("at-stop-all");
      }
      panel.onscroll = () => this.submenu?.position();
      this.position();
      panel.querySelector("button:enabled")?.focus({preventScroll: true});
    }

    // Session actions: Restart / Fork / Start fresh / Stop on the first level, copies and export in "Session",
    // closed sessions in "Earlier sessions". They arrive once the request's session snapshot is read.
    terminal(id) {
      const {sessions, project} = this.view.at;
      if (!sessions?.menu) return;
      const panel = this.panel;
      this.sessionHost = UI.element("div", "at-session-menu at-session-first");
      this.sessionHost.addEventListener("click", event => {
        if (event.target.closest('button:enabled:not([aria-disabled="true"])') && !event.target.closest(".context-submenu")) this.close();
      });
      const stop = panel.querySelector(".at-stop-all");
      panel.insertBefore(this.sessionHost, stop?.previousElementSibling || null);
      const actions = sessions.menu(id, parts => this.syncSession(panel, project, parts));
      if (!actions) this.sessionHost.remove();
    }

    static visibleAction(button, actions) {
      for (let node = button; node; node = node.parentElement) {
        if (node.matches('[hidden], [aria-hidden="true"], .hidden') ||
            node.style.display === "none" || node.style.visibility === "hidden") return false;
        if (node === actions) break;
      }
      return true;
    }

    syncSession(panel, project, {lifecycle, native, history}) {
      if (panel !== this.panel || !panel.isConnected || this.view.at.project !== project || !this.sessionHost) return;
      const focused = this.sessionHost.contains(document.activeElement);
      for (const menu of [this.terminalMenu, this.historyMenu]) menu?.close();
      this.terminalMenu = this.historyMenu = null;
      const host = this.sessionHost;
      host.replaceChildren();
      const visible = node => [...node.querySelectorAll("button")].some(button => SidebarPopup.visibleAction(button, node));
      if (visible(lifecycle) || visible(native) || visible(history)) host.append(UI.element("div", "at-menu-separator"));
      for (const button of lifecycle.querySelectorAll(":scope > button")) {
        button.classList.add("context-item");
        host.append(button);
      }
      if (visible(native)) {
        this.terminalMenu = new TaskSubmenu(this, "Session", "terminal", () => native);
        host.append(this.terminalMenu.wrapper);
      }
      if (visible(history)) {
        this.historyMenu = new TaskSubmenu(this, "Earlier sessions", "history", () => history);
        host.append(this.historyMenu.wrapper);
      }
      if (focused) host.querySelector("button:enabled")?.focus();
      this.position();
    }

    statusOptions(row) {
      const list = UI.element("div");
      if (this.view.canMove(row)) this.option("Top of section", "arrow-up", () => this.view.moveToTop(row), list, "move-active-to-top");
      if (this.view.at.tickets?.status) for (const [status, label, icon] of [
        ["in_progress", "Active", "play"], ["backlog", "Backlog", "list-unordered"], ["blocked", "Blocked…", "circle-slash"],
      ]) {
        const option = this.option(label, icon, () => void this.setStatus(row, status), list);
        if (row.item.status === status) {
          option.setAttribute("aria-current", "true");
          option.disabled = status !== "blocked";
        }
      }
      return list;
    }

    async setStatus(row, status) {
      const tickets = this.view.at.tickets;
      if (status !== "blocked") return tickets?.status?.(row.id, status);
      const reason = await window.TermdeckDialogs.prompt("What is this request blocked on?",
        row.item.extra?.blocked_reason || "", {title: "Mark blocked", confirmLabel: "Mark blocked"});
      if (reason === null || reason === undefined) return false;
      return tickets?.status?.(row.id, status, reason.trim());
    }

    separator() { this.panel.append(UI.element("div", "at-menu-separator")); }

    option(label, icon, action, parent = this.panel, shortcut) {
      const button = UI.button(label, icon, () => {
        this.close(true);
        action();
      }, "context-item");
      button.append(UI.element("span", "at-option-label", label));
      this.view.hint(button, shortcut);
      button.onpointermove = () => {
        if (parent === this.panel) this.submenu?.close();
      };
      parent.append(button);
      return button;
    }
  }

  class TaskSubmenu {
    constructor(popup, label, icon, content, shortcut) {
      this.popup = popup;
      this.content = content;
      this.wrapper = UI.element("div", "context-submenu");
      this.trigger = UI.button(label, icon, () => this.show(true), "context-item");
      this.trigger.setAttribute("aria-haspopup", "true");
      this.trigger.setAttribute("aria-expanded", "false");
      const arrow = UI.icon("chevron-right");
      arrow.classList.add("context-submenu-arrow");
      this.trigger.append(UI.element("span", "at-option-label", label));
      popup.view.hint(this.trigger, shortcut);
      this.trigger.append(arrow);
      this.menu = UI.element("div", "context-submenu-menu");
      this.menu.tabIndex = -1;
      this.menu.onclick = event => {
        if (event.target.closest('button:enabled:not([aria-disabled="true"])')) popup.close();
      };
      this.wrapper.append(this.trigger, this.menu);
      popup.panel.append(this.wrapper);
      this.trigger.onpointermove = event => {
        if (event.pointerType === "mouse" && this.popup.submenu !== this) this.show(false);
      };
      this.wrapper.onpointerleave = event => {
        if (event.pointerType === "mouse" && !this.inline && !this.menu.contains(document.activeElement)) this.close();
      };
      this.changes = new MutationObserver(() => this.ready());
    }

    show(focus) {
      const popup = this.popup;
      if (popup.submenu !== this) {
        popup.submenu?.close();
        popup.submenu = this;
        this.wrapper.classList.add("open");
        this.trigger.setAttribute("aria-expanded", "true");
        this.changes.observe(this.menu, {childList: true, subtree: true});
        this.menu.replaceChildren(this.content());
        popup.resize.observe(this.menu);
      }
      if (focus) this.menu.focus({preventScroll: true});
      this.ready();
      if (focus && this.inline) this.menu.scrollIntoView({block: "nearest"});
    }

    ready() {
      if (this.popup.submenu !== this) return;
      for (const button of this.menu.querySelectorAll("button")) button.classList.add("context-item");
      this.popup.position();
      if (this.menu === document.activeElement) this.menu.querySelector("button:enabled")?.focus();
    }

    get inline() {
      return getComputedStyle(this.menu).position === "static";
    }

    position() {
      if (this.inline) return;
      const anchor = this.trigger.getBoundingClientRect();
      const {width, height} = this.menu.getBoundingClientRect();
      const side = anchor.right + width <= innerWidth - 6 ? anchor.right - 1 : anchor.left - width + 1;
      this.menu.style.left = Math.max(6, Math.min(side, innerWidth - width - 6)) + "px";
      this.menu.style.top = Math.max(6, Math.min(anchor.top - 4, innerHeight - height - 6)) + "px";
    }

    close(restore = false) {
      if (this.popup.submenu !== this) return;
      this.changes.disconnect();
      this.popup.resize.unobserve(this.menu);
      this.popup.submenu = null;
      this.wrapper.classList.remove("open");
      this.trigger.setAttribute("aria-expanded", "false");
      if (restore) this.trigger.focus({preventScroll: true});
    }
  }

  class TaskActivity {
    static sessionId(item) {
      const extra = item.extra;
      return extra?.interactive ? extra.coordinator : extra?.agent_terminal;
    }

    static time(value) {
      if (!value) return 0;
      const timestamp = Number(value);
      if (!Number.isFinite(timestamp)) return Date.parse(value) || 0;
      return timestamp > 1e12 ? timestamp : timestamp * 1000;
    }

    static inactive(signal) {
      return /^(queued|waiting|blocked|pending|idle|done|finished|completed?|cancelled|failed|stopped)\b/i.test(
        signal?.trim() || "");
    }

    static working(item, items, own) {
      const {extra, id} = item;
      if (extra?.is_live || own || (extra?.kind !== "task" && extra?.agent_terminal)) return true;
      // A bound terminal's live state is the truth; its last progress note can be stale.
      if (!TaskActivity.sessionId(item) && /^(working|reviewing|continuing)\b/i.test(extra?.progress?.trim() || "")) return true;
      return extra?.working_agents?.some(agent => agent.name?.startsWith(id + "/") && !items.has(agent.name)
        && !TaskActivity.inactive(agent.progress) && !TaskActivity.inactive(agent.status));
    }

    constructor(items, observed) {
      this.observed = observed;
      this.active = new Set();
      this.work = new Set();
      this.times = new Map();
      this.order = [];
      const pending = new Map();
      for (const {parent_id} of items.values()) pending.set(parent_id, (pending.get(parent_id) || 0) + 1);
      for (const item of items.values()) {
        if (!pending.has(item.id)) this.order.push(item);
        const own = item.extra?.working_agents?.find(agent => agent.name === item.id);
        if (!TaskTree.active(item, own)) continue;
        const working = TaskActivity.working(item, items, own);
        if (item.status === "backlog" && !working) continue;
        this.active.add(item.id);
        if (working) this.work.add(item.id);
      }
      for (const {id, parent_id} of this.order) {
        const parent = items.get(parent_id);
        if (!parent) continue;
        if (this.work.has(id)) this.work.add(parent_id);
        pending.set(parent_id, pending.get(parent_id) - 1);
        if (!pending.get(parent_id)) this.order.push(parent);
      }
      for (const id of observed.keys()) if (!items.has(id)) observed.delete(id);
    }

    refresh(app) {
      const now = Date.now();
      const sessions = new Map();
      if (Array.isArray(app?.sessions)) {
        for (const session of app.sessions) sessions.set(session.session_id, session);
      }
      this.times.clear();
      for (const item of this.order) {
        const {id, parent_id, extra} = item;
        const sid = TaskActivity.sessionId(item);
        const session = sessions.get(sid);
        const time = TaskActivity.time;
        const observed = this.work.has(id) ? now : Math.max(this.observed.get(id) || 0,
          time(app?.sessionActivityAt?.get(sid)), time(session?.last_activity_at), time(session?.processing_since));
        if (observed) this.observed.set(id, observed);
        let latest = Math.max(this.times.get(id) || 0, observed, time(item.last_updated_est));
        for (const update of extra?.updates || []) latest = Math.max(latest, time(update.at));
        this.times.set(id, latest);
        if (parent_id) this.times.set(parent_id, Math.max(latest, this.times.get(parent_id) || 0));
      }
      this.age = app?.settings && app.terminalAgeColorForActivityTime && Object.create(app, {
        latestTerminalActivityTime: {value: () => now},
      });
      this.colors = new Map();
    }

    color(id) {
      const timestamp = this.times.get(id) || 0;
      if (!this.colors.has(timestamp)) {
        this.colors.set(timestamp, this.age?.terminalAgeColorForActivityTime(timestamp) || "");
      }
      return this.colors.get(timestamp);
    }
  }

  class TaskFold {
    static labels = {open: "Active", backlog: "Backlog", done: "Done"};

    constructor(view, parent, kind) {
      this.view = view;
      this.kind = kind;
      this.expanded = view.savedFolds.get(JSON.stringify([parent, kind])) ?? (kind === "open");
      this.button = UI.button("", "chevron-right", () => this.toggle(), "at-fold-toggle at-" + kind + "-toggle");
      this.text = document.createTextNode("");
      this.button.append(this.text);
      this.button.onkeydown = event => this.keydown(event);
    }

    update(items, section) {
      this.first = items[0]?.id;
      const label = TaskFold.labels[this.kind] + " (" + items.length + ")";
      if (this.text.data !== label) {
        this.text.data = this.button.title = label;
        this.button.setAttribute("aria-label", label);
      }
      if (items.some(item => this.view.model.keepOpen.has(item.id))) this.expanded = true;
      this.open = !!this.view.model.query || this.expanded;
      this.button.setAttribute("aria-expanded", String(this.open));
      this.button.disabled = !items.length || !!this.view.model.query;
    }

    section() {
      if (!this.header) {
        this.header = UI.element("div", "at-request-section");
        if (this.kind !== "done") {
          const status = this.kind === "open" ? "active" : "backlog";
          this.creator = UI.element("div", "at-creator");
          this.add = UI.button("New request in " + TaskFold.labels[this.kind], "add", () => {
            this.expanded = true;
            this.view.saveExpansion();
            this.view.render();
            this.view.create(this.view.focus, this.creator, status);
          });
          if (this.kind === "open") this.add.title = this.view.at.app?.shortcutTitle?.(this.add.title, "new-terminal") || this.add.title;
          this.header.append(this.add);
        }
      }
      if (this.button.parentElement !== this.header) this.header.prepend(this.button);
      if (this.add) {
        const parent = this.view.model.items.get(this.view.focus);
        this.add.hidden = !!parent && (parent.extra?.interactive === false || parent.status === "done");
        this.add.disabled = !this.view.at.tickets?.create || !!this.view.at.app?.readOnlyMode;
        this.creator.hidden = !this.open || this.add.hidden || this.add.disabled;
        return [this.header, this.creator];
      }
      return [this.header];
    }

    toggle() {
      this.expanded = !this.expanded;
      this.view.saveExpansion();
      this.view.render();
    }

    keydown(event) {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key === "ArrowRight") {
        if (this.open) this.view.rows.get(this.first)?.title.focus();
        else this.toggle();
      } else if (event.key === "ArrowLeft") {
        if (this.open) this.toggle();
        else this.button.closest(".at-branch")?.querySelector(".at-task-title")?.focus();
      } else return;
      event.preventDefault();
    }
  }

  class RequestIdentity {
    static kinds = {
      task: ["expert", "Project expert"], domain: ["expert", "Domain expert"],
      code: ["code", "Coder request"], reader: ["reader", "Reader request"], ops: ["ops", "DevOps request"],
      ux: ["paintcan", "UX request"], browser: ["browser", "Browser request"],
    };

    static shapes = {
      expert: `<circle cx="10.8" cy="6.3" r="5"/>
        <path d="M3 19.8v-3.4c0-3.3 2.4-4.9 5.2-5.3 1.9 1.2 4.3 1.2 6.3 0 1.1.3 2.1.8 3 1.4M3 19.8l2.1 1M6.6 17.6v4.1c2.3.6 4.6.8 6.9.6"/>
        <path d="m18 13 1.5 3.3 3.6.4-2.7 2.4.7 3.5-3.1-1.8-3.1 1.8.7-3.5-2.7-2.4 3.6-.4z"/>`,
      reader: `<rect x="1.6" y="8" width="9.4" height="9" rx="2.6"/><rect x="13" y="8" width="9.4" height="9" rx="2.6"/>
        <path d="M11 11.8h2M1.6 10.4 4.4 3.5H7m15.4 6.9-2.8-6.9H17"/>`,
      code: `<rect x="2.5" y="4.5" width="19" height="15" rx="2.5"/><path d="m6.5 9 4 3-4 3m7 0h5"/>`,
      browser: `<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>`,
      ops: `<path d="M9 2h6l.6 3 2 1 2.6-1.3 2.8 4.8-2.3 1.9v1.2l2.3 1.9-2.8 4.8-2.6-1.3-2 1-.6 3H9l-.6-3-2-1-2.6 1.3L1 14.5l2.3-1.9v-1.2L1 9.5l2.8-4.8L6.4 6l2-1z"/><circle cx="12" cy="12" r="4.4"/>`,
    };

    static describe(item) {
      const extra = item.extra;
      const domains = extra?.packages?.length ? extra.packages : [extra?.owner].filter(Boolean);
      const scope = domains.filter(domain => domain !== ".").join(", ");
      const kind = extra?.kind ?? item.kind;
      const role = kind === "task" && (item.parent_id || (extra?.owner && extra.owner !== ".")) ? "domain" : kind || "request";
      const [glyph, label] = this.kinds[role] || ["tasklist", "Request"];
      const description = [label, scope, extra?.agent_model, extra?.agent_effort].filter(Boolean).join(" · ");
      return {role, glyph, scope, description};
    }

    static icon(node, identity) {
      if (node.dataset.role !== identity.role) {
        if (node.dataset.glyph) node.classList.remove("codicon", "codicon-" + node.dataset.glyph);
        node.dataset.role = identity.role;
        node.dataset.glyph = identity.glyph;
        const shape = this.shapes[identity.glyph];
        if (shape) {
          node.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">${shape}</svg>`;
        } else {
          node.replaceChildren();
          node.classList.add("codicon", "codicon-" + identity.glyph);
        }
      }
      node.title = identity.description;
      node.setAttribute("aria-label", identity.description);
    }
  }
  window.ATRequestIdentity = RequestIdentity;
  window.ATRequestUsage = RequestUsage;

  class TaskRow {
    constructor(view, id) {
      this.view = view;
      this.id = id;
      this.node = UI.element("div", "at-branch");
      this.row = UI.element("div", "at-row session-item");
      this.row.dataset.taskId = id;
      this.creator = UI.element("div", "at-creator");
      this.stack = UI.element("div", "agent-stack");
      this.stack.dataset.parentId = id;
      this.children = UI.element("div", "agent-stack-children");
      this.toggle = UI.button("Toggle children", "chevron-right", () => this.expand(), "item-stack-toggle at-toggle");
      this.rule = UI.button("Toggle children", null, () => this.expand(), "agent-stack-rule");
      this.rule.tabIndex = -1;
      this.summary = UI.button("Expand", null, () => this.expand(), "agent-stack-summary");
      this.summaryDot = UI.element("span", "status-dot");
      this.summaryDot.setAttribute("aria-hidden", "true");
      this.names = UI.element("span", "agent-stack-names");
      this.summary.append(this.summaryDot, this.names);
      const activate = event => {
        if (view.pick(id, event)) return;
        const {at} = view;
        const alreadySelected = at.selected === id;
        at.select(id);
        if (alreadySelected && at.sessions?.entry) at.sessions.refreshSelection?.({leaveHistory: true});
        at.app?.collapseMobileSidebarAfterSelection?.();
      };
      this.title = UI.button("", null, activate, "at-task-title session-title");
      this.domainLabel = UI.element("span", "at-task-domain");
      this.domainLabel.hidden = true;
      this.text = document.createTextNode("");
      this.title.append(this.domainLabel, this.text);
      this.blocked = UI.element("span", "at-blocked codicon codicon-circle-slash");
      this.blocked.setAttribute("role", "img");
      this.kind = UI.element("span", "at-kind at-role-icon");
      this.kind.setAttribute("role", "img");
      // The ring on a row whose request (or a child of it) asks something opens that question.
      this.kind.addEventListener("click", event => {
        const questions = view.at.questions;
        if (!this.kind.classList.contains("at-asks") || !questions?.open) return;
        event.stopPropagation();
        view.at.select(id);
        questions.open(id);
      });
      this.meta = UI.element("div", "at-meta");
      this.add = UI.button("New child request", "add", () => view.create(id, this.creator));
      this.add.classList.add("at-add");
      this.more = UI.button("More actions", "more", () => view.popup.task(this));
      this.more.setAttribute("aria-haspopup", "true");
      this.usage = UI.element("span", "at-row-usage");
      this.usage.id = `at-request-usage-${encodeURIComponent(id)}`;
      this.title.setAttribute("aria-describedby", this.usage.id);
      this.row.append(this.toggle, this.kind, this.title, this.meta, this.usage, this.add, this.more);
      this.row.addEventListener("pointerenter", event => {
        if (event.pointerType !== "mouse" && (event.pointerType !== "pen" || event.buttons)) return;
        this.usageHovered = true;
        this.showUsage();
      });
      this.row.addEventListener("pointerleave", () => {
        this.usageHovered = false;
        this.showUsage(false);
      });
      this.row.addEventListener("focusin", event => {
        this.usageFocused = view.pointerType !== "touch" && event.target.matches(":focus-visible");
        this.showUsage(this.usageFocused);
      });
      this.row.addEventListener("focusout", event => {
        if (this.row.contains(event.relatedTarget)) return;
        this.usageFocused = false;
        this.showUsage(false);
      });
      this.node.append(this.row, this.creator);
      this.title.onkeydown = event => this.keydown(event);
      this.row.ondblclick = event => {
        if (this.onSurface(event) && !event.shiftKey && !event.metaKey && !event.ctrlKey) view.goTo(id);
      };
      this.row.oncontextmenu = event => {
        event.preventDefault();
        if (!view.drag.held) view.popup.task(this, event);
      };
      this.row.onpointerdown = event => {
        if (this.onSurface(event) && !event.shiftKey && !event.metaKey && !event.ctrlKey) view.drag.start(this, event);
      };
      this.row.onclick = event => { if (this.onSurface(event)) activate(event); };
    }

    showUsage(load = true) {
      const visible = !!(this.usageFocused || this.usageHovered);
      this.row.classList.toggle("at-usage-visible", visible);
      if (visible) this.positionTooltip();
      if (load && (this.usageHovered || this.usageFocused)) void this.loadUsage();
    }

    positionTooltip() {
      const bounds = this.view.root.parentElement.getBoundingClientRect();
      this.row.classList.toggle("at-usage-above", this.row.getBoundingClientRect().bottom + this.usage.offsetHeight + 4 > Math.min(bounds.bottom, innerHeight));
    }

    updateTooltip() {
      const detail = [this.tooltip, this.usageSummary].filter(Boolean).join("\n");
      // The overlay shows this on hover and focus; a native tooltip on top of it would say it twice.
      if (this.title.title) this.row.title = this.title.title = "";
      if (this.usage.textContent !== detail) this.usage.textContent = detail;
      if (this.usageFocused || this.usageHovered) this.positionTooltip();
    }

    async loadUsage() {
      const {project, usage} = this.view;
      if (!project || this.usageLoading) return;
      this.usageLoading = true;
      if (!this.usageSummary) {
        this.usageSummary = "Loading usage…";
        this.updateTooltip();
      }
      try {
        const data = await usage.get(project, this.id);
        if (this.view.project !== project || this.view.at.project !== project || this.view.rows.get(this.id) !== this) return;
        this.usageSummary = RequestUsage.summary(data);
        this.updateTooltip();
      } finally { this.usageLoading = false; }
    }

    onSurface(event) {
      return event.target === this.title || !event.target.closest("button, input, select, textarea, a");
    }

    expand() {
      const {expanded} = this.view;
      if (expanded.has(this.id)) expanded.delete(this.id);
      else expanded.add(this.id);
      this.view.saveExpansion();
      const fromSummary = this.summary === document.activeElement;
      this.view.render();
      if (fromSummary) this.toggle.focus({preventScroll: true});
    }

    keydown(event) {
      const {key} = event;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (key === "ArrowRight") {
        if (this.collapsed) this.expand();
        else this.children.querySelector(TaskSidebar.navigation)?.focus();
      } else if (key === "ArrowLeft") {
        if (!this.collapsed && !this.toggle.disabled) this.expand();
        else {
          const {model} = this.view;
          const kind = model.partition(this.item);
          if (!model.query && (kind !== "open" || model.parents.get(this.id) === this.view.focus)) {
            this.view.fold(model.parents.get(this.id), kind).button.focus();
          } else this.node.parentElement.closest(".at-branch")?.querySelector(".at-task-title")?.focus();
        }
      } else if (key === "Enter" && event.shiftKey) this.view.goTo(this.id);
      else if (key === "ContextMenu" || (key === "F10" && event.shiftKey)) this.view.popup.task(this);
      else return;
      event.preventDefault();
    }

    updateStack({open, backlog, done}) {
      const hasChildren = !!(open.length || backlog.length || done.length);
      const {expanded, model} = this.view;
      this.collapsed = hasChildren && !model.query && !expanded.has(this.id);
      this.toggle.hidden = !hasChildren;
      this.toggle.disabled = this.rule.disabled = !hasChildren || !!model.query;
      const label = (this.collapsed ? "Expand " : "Collapse ") + this.item.title;
      for (const button of [this.toggle, this.rule]) {
        button.title = label;
        button.setAttribute("aria-expanded", String(!this.collapsed));
        button.setAttribute("aria-label", label);
      }
      if (hasChildren) this.title.setAttribute("aria-expanded", String(!this.collapsed));
      else this.title.removeAttribute("aria-expanded");
      if (!hasChildren || (this.collapsed && !open.length)) {
        this.stack.remove();
        this.children.replaceChildren();
        return;
      }
      if (!this.stack.parentNode) this.node.append(this.stack);
      this.stack.classList.toggle("expanded", !this.collapsed);
      this.stack.classList.toggle("collapsed", this.collapsed);
      if (this.collapsed) {
        this.summaryDot.classList.toggle("processing", open.some(child => this.view.activity.work.has(child.id)));
        const names = open.map(item => item.title).join(" · ");
        const counts = this.descendantCounts();
        const parts = [["working", counts.working, "at-stack-working"], ["waiting on you", counts.waiting, "at-stack-waiting"],
          ["open", counts.open, ""], ["done", counts.done, ""]].filter(([, count]) => count);
        const text = parts.map(([word, count]) => count + " " + word).join(" · ");
        if (this.namesKey !== text) {
          this.namesKey = text;
          this.names.replaceChildren(...parts.map(([word, count, className]) =>
            UI.element("span", ("at-stack-count " + className).trim(), count + " " + word)));
        }
        this.summary.title = names;
        this.summary.setAttribute("aria-label", label + ": " + text + ". " + names);
      }
      UI.reconcile(this.stack, [this.rule, this.collapsed ? this.summary : this.children]);
    }

    // Counts over the whole subtree that is shown, for the summary line of a collapsed parent.
    descendantCounts() {
      const {model, activity} = this.view;
      const waiting = new Set((this.view.at.questions?.rows || []).map(question => question.task_id));
      const counts = {working: 0, waiting: 0, open: 0, done: 0};
      const seen = new Set();
      const stack = [this.id];
      while (stack.length) {
        const id = stack.pop();
        if (seen.has(id)) continue;
        seen.add(id);
        const {open, backlog, done} = model.branch(id);
        for (const child of [...open, ...backlog, ...done]) {
          if (child.status === "done") counts.done++;
          else {
            counts.open++;
            if (activity.work.has(child.id)) counts.working++;
            if (waiting.has(child.id)) counts.waiting++;
          }
          stack.push(child.id);
        }
      }
      return counts;
    }

    // Unbound and never run: an interactive request with no agent session yet.
    static notStarted(item, working) {
      const extra = item.extra;
      return item.status !== "done" && extra?.interactive !== false && !extra?.coordinator && !extra?.agent_terminal &&
        !extra?.is_live && !working;
    }

    update(item, depth, children) {
      this.item = item;
      const {extra, title, status} = item;
      const {at} = this.view;
      this.updateStack(children);
      this.node.classList.toggle("terminal-group", depth === 0);
      if (this.text.data !== title) this.text.data = title;
      const identity = RequestIdentity.describe(item);
      const {scope} = identity;
      // The domain shows only where it changes: under a parent in the same domain it is noise.
      const parent = this.view.model.items.get(item.parent_id);
      const parentScope = parent ? RequestIdentity.describe(parent).scope : this.view.domain === "." ? "" : this.view.domain;
      const shown = scope && scope !== parentScope ? scope.split(", ").map(path => path.split("/").at(-1)).join(", ") : "";
      this.domainLabel.hidden = !shown;
      this.domainLabel.title = shown ? scope : "";
      const domainPrefix = shown ? shown + " ·" : "";
      if (this.domainLabel.textContent !== domainPrefix) this.domainLabel.textContent = domainPrefix;
      this.title.setAttribute("aria-label", [scope, title].filter(Boolean).join(" · "));
      RequestIdentity.icon(this.kind, identity);
      const reason = this.view.model.blockedReason(item);
      if (reason) {
        this.blocked.title = reason;
        this.blocked.setAttribute("aria-label", reason);
        if (!this.blocked.parentNode) this.title.after(this.blocked);
      } else this.blocked.remove();
      const working = this.view.activity.work.has(this.id);
      const notStarted = TaskRow.notStarted(item, working);
      this.row.classList.toggle("at-not-started", notStarted);
      this.tooltip = [title, this.kind.title, status === "blocked" ? reason : status?.replaceAll("_", " "),
        working && "Working", notStarted && "Not started", extra?.updates?.[0]?.text].filter(Boolean).join("\n");
      this.updateTooltip();
      this.add.hidden = extra?.interactive === false || status === "done";
      this.add.disabled = !at.tickets?.create;
      for (const button of [this.add, this.more]) button.setAttribute("aria-label", button.title + ": " + title);
      if (!this.meta.contains(document.activeElement)) {
        const metadata = at.tickets?.metadata?.(item);
        if (metadata && !metadata.isEqualNode(this.meta.firstChild)) this.meta.replaceChildren(metadata);
      }
      this.select();
      this.showHit(this.view.requestSearch.hits.get(this.id));
    }

    // A conversation hit sits under its row: the newest matching line, and the hit count when there are more.
    showHit(hit) {
      if (!hit) {
        this.hit?.remove();
        return;
      }
      if (!this.hit) {
        this.hit = UI.element("button", "at-search-hit");
        this.hit.type = "button";
        this.hit.onclick = event => {
          event.stopPropagation();
          void this.view.requestSearch.open(this.id);
        };
      }
      const query = this.view.model.query;
      if (this.hitShown !== hit || this.hitQuery !== query) {
        this.hitShown = hit;
        this.hitQuery = query;
        const text = UI.element("span", "at-search-hit-text");
        text.append(...RequestSearch.highlight(hit.match.text, query));
        const count = hit.count > 1 ? hit.count + " hits" : "";
        this.hit.replaceChildren(UI.icon("comment"), text, ...(count ? [UI.element("span", "at-search-hit-count", count)] : []));
        const label = `Open ${this.item.title} at the conversation match: ${text.textContent}${count ? " (" + count + ")" : ""}`;
        this.hit.setAttribute("aria-label", label);
        this.hit.title = label;
      }
      if (this.hit.previousElementSibling !== this.row) this.row.after(this.hit);
    }

    indicators() {
      const {app} = this.view.at;
      const {activity} = this.view;
      const sid = TaskActivity.sessionId(this.item);
      const asks = !!this.title.querySelector(".at-question-mark");
      this.kind.classList.toggle("at-asks", asks);
      const attention = asks || !!(sid && app?.attentionSessions?.has(sid));
      const processing = !attention && activity.work.has(this.id);
      const unread = !attention && !processing && !!(sid && app?.unreadSessions?.has(sid));
      this.kind.classList.toggle("attention", attention);
      this.kind.classList.toggle("processing", processing);
      this.kind.classList.toggle("unread", unread);
      this.kind.classList.toggle("idle", !attention && !processing && !unread);
      this.title.classList.toggle("session-title-unread", unread);
      const color = activity.color(this.id);
      if (color !== this.color) {
        this.color = color;
        this.row.style.setProperty("--session-age-color", color);
      }
    }

    select() {
      this.indicators();
      const selected = this.view.at.selected === this.id;
      const picked = this.view.picked.has(this.id);
      this.row.classList.toggle("active", selected);
      this.row.classList.toggle("at-picked", picked);
      this.title.setAttribute("aria-pressed", String(picked));
      this.title.setAttribute("aria-current", String(selected));
    }
  }

  class SiblingDrag {
    static holdMs = 420;

    constructor(view) {
      this.view = view;
      window.addEventListener("pointermove", event => this.move(event));
      window.addEventListener("pointerup", event => this.end(event));
      window.addEventListener("pointercancel", () => this.end());
      window.addEventListener("blur", () => this.end());
      window.addEventListener("keydown", event => {
        if (event.key === "Escape" && this.source) {
          event.stopPropagation();
          this.end();
        }
      }, true);
      view.tree.addEventListener("touchmove", event => {
        if (this.held && event.cancelable) event.preventDefault();
      }, {passive: false});
      view.tree.addEventListener("click", event => {
        if (this.suppressClick && event.detail) {
          event.stopImmediatePropagation();
          event.preventDefault();
        }
      }, true);
      view.tree.addEventListener("pointerdown", () => {
        this.suppressClick = false;
        this.end();
      }, true);
    }

    start(row, event) {
      if (!event.isPrimary || event.button || this.view.pending || !this.view.at.api) return;
      this.source = row;
      this.startEvent = event;
      this.timer = setTimeout(() => {
        this.held = true;
        this.suppressClick = true;
        row.row.classList.add("at-held");
        if (row.row.isConnected) row.row.setPointerCapture(event.pointerId);
      }, SiblingDrag.holdMs);
    }

    move(event) {
      if (!this.source || event.pointerId !== this.startEvent.pointerId) return;
      const {clientX: x, clientY: y} = event;
      if (!this.held) {
        if (Math.hypot(x - this.startEvent.clientX, y - this.startEvent.clientY) > 8) this.end();
        return;
      }
      this.clearTarget();
      const hit = document.elementFromPoint(x, y)?.closest(".at-row");
      const target = this.view.rows.get(hit?.dataset.taskId);
      if (!target || target === this.source || !this.view.model.siblings(this.source.item, target.item)) return;
      this.target = target;
      const bounds = hit.getBoundingClientRect();
      this.after = y >= bounds.top + bounds.height / 2;
      hit.classList.add(this.after ? "at-after" : "at-before");
    }

    clearTarget() {
      this.target?.row.classList.remove("at-after", "at-before");
      this.target = null;
    }

    end(event) {
      if (!this.source || (event && event.pointerId !== this.startEvent.pointerId)) return;
      clearTimeout(this.timer);
      if (event && this.held) this.move(event);
      const {source, target, after, view} = this;
      source.row.classList.remove("at-held");
      this.clearTarget();
      this.held = false;
      this.source = null;
      if (view.deferred) view.render(true);
      if (!event || !target || !source.row.isConnected || !target.row.isConnected) return;
      const order = view.model.reorder(source.item, target.item, after);
      if (order && order.some((id, index) => id !== view.model.order[index])) void view.saveOrder(order);
    }
  }

  // ⌘⇧S scopes. "Requests" is the in-browser filter it always was and stays the default. The conversation scopes also
  // ask TermDeck's transcript index (/api/history-search) and put each hit on the request that owns the session.
  class RequestSearch {
    static storageKey = "agentoon.request-search.scope";
    static debounceMs = 350;
    static ownersTtl = 15000;
    static scopes = {
      requests: {label: "Requests", icon: "list-tree", placeholder: "Search requests",
        detail: "Search request titles, ids, summaries, notes and tags."},
      titles: {label: "Titles", icon: "tag", placeholder: "Search request titles",
        detail: "Search request titles and ids only."},
      conversation: {label: "Conversations", icon: "comment", placeholder: "Search requests and conversations",
        detail: "Also search the prompts and replies of each request's sessions, earlier sessions included. Skips tool calls."},
      tools: {label: "With tool calls", icon: "list-unordered", placeholder: "Search conversations and tool calls",
        detail: "As Conversations, plus tool calls and their output."},
    };

    static sleep(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }

    static normal(text) { return String(text || "").replace(/\s+/g, " ").trim().toLowerCase(); }

    // The matching line from a word just before the first query term, so a narrow row still shows it, with the term
    // marked. Tool output arrives JSON-escaped; its \n and \" read as plain text here.
    static highlight(line, query) {
      const text = String(line || "").replace(/\\[nrt]/g, " ").replace(/\\"/g, '"').replace(/\s+/g, " ").trim();
      const lower = text.toLowerCase();
      const [term, at] = query.split(" ").filter(Boolean).map(word => [word, lower.indexOf(word)])
        .filter(([, index]) => index >= 0).sort((a, b) => a[1] - b[1])[0] || ["", -1];
      if (at < 0) return [document.createTextNode(text)];
      const start = at > 24 ? text.lastIndexOf(" ", at - 12) + 1 : 0;
      return [document.createTextNode((start ? "…" : "") + text.slice(start, at)),
        UI.element("mark", "", text.slice(at, at + term.length)), document.createTextNode(text.slice(at + term.length))];
    }

    static async json(url, signal) {
      const response = await fetch(url, {headers: {Accept: "application/json"}, cache: "no-store", signal});
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) throw new Error(typeof payload?.detail === "string" ? payload.detail : `HTTP ${response.status}`);
      return payload;
    }

    constructor(view) {
      this.view = view;
      this.hits = new Map();
      this.searched = "";
      this.timer = 0;
      this.controller = null;
      this.owners = null;
      let saved = null;
      try { saved = localStorage.getItem(RequestSearch.storageKey); } catch (_) { /* private mode: default scope */ }
      this.scope = Object.hasOwn(RequestSearch.scopes, saved) ? saved : "requests";
      this.button = UI.button("", null, () => this.toggleMenu(), "terminal-search-scope at-search-scope");
      this.button.setAttribute("aria-haspopup", "menu");
      this.button.setAttribute("aria-controls", "context-menu");
      this.button.setAttribute("aria-expanded", "false");
      this.icon = UI.icon("list-tree");
      this.button.append(this.icon, UI.icon("chevron-down"));
      view.searchBox.append(this.button);
      this.status = UI.element("div", "at-search-status");
      this.status.setAttribute("role", "status");
      this.status.hidden = true;
      view.search.addEventListener("keydown", event => {
        if (event.key === "ArrowDown" && event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
          event.preventDefault();
          event.stopPropagation();
          this.toggleMenu();
        } else if (event.key === "Enter" && this.timer) {
          clearTimeout(this.timer);
          this.timer = 0;
          void this.run();
        }
      });
      this.label();
    }

    get transcripts() { return this.scope === "conversation" || this.scope === "tools"; }

    label() {
      const {label, icon, detail, placeholder} = RequestSearch.scopes[this.scope];
      this.icon.className = "codicon codicon-" + icon;
      this.button.setAttribute("aria-label", `Search scope: ${label}`);
      this.button.title = `${label} — ${detail} (⌥↓ from the search field)`;
      this.view.search.placeholder = placeholder;
      this.view.search.setAttribute("aria-label", placeholder);
    }

    toggleMenu() {
      this.view.at.app?.toggleSearchScopeMenu?.(this.button, RequestSearch.scopes, this.scope, "Request search scope",
        value => this.pick(value));
    }

    pick(value) {
      this.scope = value;
      try { localStorage.setItem(RequestSearch.storageKey, value); } catch (_) { /* kept for this page only */ }
      this.label();
      this.view.search.focus({preventScroll: true});
      this.input(true);
    }

    matches(item, query) {
      const fields = this.scope === "titles" ? [item.title, item.id] : [item.title, item.id, item.summary, item.notes, item.tags];
      return fields.some(text => text?.toLowerCase().includes(query)) || this.hits.has(item.id);
    }

    show(text, busy = false) {
      this.status.hidden = !text;
      this.status.classList.toggle("at-searching", busy);
      this.status.setAttribute("aria-busy", String(busy));
      if (this.status.textContent !== text) this.status.textContent = text;
    }

    cancel() {
      clearTimeout(this.timer);
      this.timer = 0;
      this.controller?.abort();
      this.controller = null;
      this.hits.clear();
      this.searched = "";
      this.show("");
    }

    reset() {
      this.cancel();
      this.owners = null;
    }

    // Each render checks the query: a search cleared elsewhere (drill, new request, project change) drops its hits.
    sync(query) {
      if (!query) {
        if (this.timer || this.controller || this.hits.size || !this.status.hidden) this.cancel();
      } else if (this.searched && this.searched !== query) this.hits.clear();
    }

    input(now = false) {
      this.cancel();
      if (this.transcripts && this.view.search.value.trim()) {
        this.show("Searching conversations…", true);
        if (now) void this.run();
        else this.timer = setTimeout(() => {
          this.timer = 0;
          void this.run();
        }, RequestSearch.debounceMs);
      }
      this.view.render();
    }

    async run() {
      const query = this.view.search.value.trim();
      const {project} = this.view;
      if (!query || !project || !this.transcripts) return;
      this.controller?.abort();
      const controller = this.controller = new AbortController();
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
      this.show("Searching conversations…", true);
      try {
        const params = new URLSearchParams({q: query, include_operations: String(this.scope === "tools")});
        const [payload, owners] = await Promise.all([RequestSearch.json(`/api/history-search?${params}`, signal),
          this.sessionOwners(project, signal)]);
        if (controller !== this.controller) return;
        this.collect(payload.results, owners);
        this.searched = query.toLowerCase();
        const count = [...this.hits.values()].reduce((sum, hit) => sum + hit.count, 0);
        const indexing = payload.indexing ? " · still indexing history" : "";
        this.show(this.hits.size
          ? `${this.hits.size} request${this.hits.size === 1 ? "" : "s"} with ${count} conversation hit${count === 1 ? "" : "s"}${indexing}`
          : `No conversation hits${indexing}`);
      } catch (error) {
        if (controller !== this.controller) return;
        this.show(`Conversation search unavailable (${error.message}). Showing request matches only.`);
      } finally {
        if (controller === this.controller) this.controller = null;
      }
      this.view.render();
    }

    async sessionOwners(project, signal) {
      const cached = this.owners;
      if (cached?.project === project && Date.now() - cached.at < RequestSearch.ownersTtl) return cached.map;
      const payload = await RequestSearch.json(`/api/at/tickets/sessions?project=${encodeURIComponent(project)}`, signal);
      const map = new Map(Object.entries(payload.owners || {}));
      this.owners = {project, at: Date.now(), map};
      return map;
    }

    // Results arrive newest transcript first: a request keeps the newest snippet and adds up the hits of all its sessions.
    collect(results, owners) {
      const items = new Set(this.view.at.items.map(item => item.id));
      for (const result of Array.isArray(results) ? results : []) {
        const sub = !!result.is_subagent;
        const conversation = sub ? result.parent_agent_session_id : result.agent_session_id;
        const session = sub ? result.parent_open_session_id || result.parent_closed_session_id
          : result.open_session_id || result.closed_session_id;
        const owner = [session, conversation && `${result.agent_kind}:${conversation}`].map(key => key && owners.get(key)).find(Boolean);
        const match = result.matches?.[0];
        if (!owner || !items.has(owner) || !match) continue;
        const count = Math.max(1, Number(result.count) || 0);
        const hit = this.hits.get(owner);
        if (hit) hit.count += count;
        else this.hits.set(owner, {count, match, session, conversation, provider: result.agent_kind});
      }
    }

    // Enter or click on a hit: open the request, the session that holds the hit (current or earlier), then the turn.
    async open(id) {
      const hit = this.hits.get(id);
      const {at} = this.view;
      const sessions = at.sessions;
      if (!hit) return;
      const query = this.view.search.value.trim();
      const title = at.items.find(item => item.id === id)?.title || id;
      at.returnToTask?.();
      if (at.selected !== id) at.select(id);
      at.app?.collapseMobileSidebarAfterSelection?.();
      if (!sessions) return;
      const project = at.project;
      const here = () => at.project === project && at.selected === id;
      const ready = () => here() && sessions.snapshot?.id === id && sessions.current();
      for (const started = Date.now(); !ready() && here() && Date.now() - started < 8000;) await RequestSearch.sleep(100);
      if (!ready()) return;
      const {snapshot} = sessions;
      const session = snapshot.session;
      const same = entry => entry?.provider === hit.provider && entry.agent_session_id === hit.conversation;
      const current = (session && (session.session_id === hit.session ||
        (session.agent_kind === hit.provider && session.agent_session_id === hit.conversation))) || same(snapshot.current_history);
      const earlier = current ? null : (snapshot.history || []).find(same);
      if (earlier) await sessions.openHistory(earlier);
      else if (sessions.entry && !sessions.entry.legacy) sessions.showCurrentTask();
      if (!here()) return;
      if (!current && !earlier && !same(snapshot.legacy_history)) {
        this.show(`Opened ${title}. The session with this hit is not listed for the request any more.`);
      } else if (!await this.reveal(id, hit, query) && here()) {
        this.show(`Opened ${title}. The hit is not in the transcript shown (it may be a hidden tool call).`);
      }
    }

    // Find the turn in the transcript, loading older pages as TermDeck's own "open at match" does, then mark it.
    async reveal(id, hit, query) {
      const {at} = this.view;
      const app = at.app;
      const body = document.getElementById("history-body");
      if (!app || !body) return false;
      const here = () => at.selected === id;
      const target = RequestSearch.normal(hit.match.text).replace(/^…+|…+$/g, "").trim();
      const terms = RequestSearch.normal(query).split(" ").filter(Boolean);
      const find = exact => [...body.children].find(node => {
        const text = RequestSearch.normal(node.textContent);
        return exact ? target.length >= 8 && text.includes(target) : terms.length > 0 && terms.every(term => text.includes(term));
      });
      for (const started = Date.now(); here() && !body.childElementCount && Date.now() - started < 5000;) await RequestSearch.sleep(100);
      await RequestSearch.sleep(150);
      let turn = null;
      for (let page = 0; here() && page < 25; page++) {
        turn = find(true);
        if (turn || !await app.loadOlderHistory?.()) break;
      }
      turn ||= here() ? find(false) : null;
      if (!turn) return false;
      turn.classList.add("history-search-target-turn");
      turn.scrollIntoView({block: "center", behavior: "smooth"});
      setTimeout(() => turn.classList.remove("history-search-target-turn"), 3200);
      return true;
    }
  }

  class TaskSidebar {
    static navigation = ".at-task-title, .at-search-hit, .at-fold-toggle:enabled";

    constructor(at, root) {
      this.at = at;
      this.root = root;
      this.popup = new SidebarPopup(this);
      this.usage = new RequestUsage();
      this.header();
      this.tools = UI.mount("at-tools");
      this.searchBox = UI.search("Search requests");
      this.searchBox.id = "at-request-search";
      this.search = this.searchBox.querySelector("input");
      this.search.title = at.app?.shortcutTitle?.("Search requests", "open-terminal-search") || "Search requests";
      this.requestSearch = new RequestSearch(this);
      this.search.oninput = () => this.requestSearch.input();
      this.searchButton = document.getElementById("project-terminal-search-btn") || UI.button("Search requests", "search", () => {});
      this.searchButton.id = "project-terminal-search-btn";
      this.searchButton.classList.add("at-icon");
      this.searchButton.setAttribute("aria-controls", this.searchBox.id);
      this.searchButton.onclick = event => {
        event.stopPropagation();
        if (at.app?.sideView !== "terminals") at.app?.setSideView?.("terminals", false);
        this.setSearchOpen(this.searchBox.hidden);
      };
      if (this.projectAdd.parentNode) this.projectAdd.before(this.searchButton);
      else this.tools.append(this.searchButton);
      this.filter = UI.button("Active only", "pulse", () => {
        this.active = !this.active;
        this.render();
      });
      this.stats = UI.button("Show task scheduling", "calendar", () => this.showStats(this.statsHidden));
      this.tools.append(this.searchBox);
      this.controls = UI.mount("at-request-controls");
      this.controls.append(this.stats, this.filter, UI.mount("at-insights"));
      const worktrees = document.getElementById("worktree-header-row");
      (worktrees || this.tools).append(this.controls);
      this.crumbs = UI.element("nav", "at-crumbs");
      this.crumbs.setAttribute("aria-label", "Request path");
      this.tree = UI.mount("at-tree");
      this.tree.setAttribute("aria-label", "Requests");
      this.tree.setAttribute("role", "region");
      const questions = new MutationObserver(records => {
        for (const {target} of records) {
          if (target.classList?.contains("at-task-title")) this.rows.get(target.parentElement?.dataset.taskId)?.indicators();
        }
      });
      questions.observe(this.tree, {childList: true, subtree: true});
      this.empty = UI.element("div", "header-picker-empty");
      this.error = UI.element("div", "at-order-error");
      this.error.setAttribute("role", "alert");
      root.append(this.tools, this.requestSearch.status, this.crumbs, this.error, this.tree, this.empty);
      this.drag = new SiblingDrag(this);
      document.addEventListener("pointerdown", event => {
        this.pointerType = event.pointerType;
        if (event.pointerType !== "touch") return;
        for (const row of this.rows.values()) {
          row.usageHovered = row.usageFocused = false;
          row.showUsage(false);
        }
      }, true);
      document.addEventListener("keydown", () => { this.pointerType = null; }, true);
      root.addEventListener("keydown", event => this.keydown(event));
      window.addEventListener("at:select", () => this.selection());
      window.addEventListener("at:data", () => this.sync());
      window.setInterval(() => this.refreshIndicators(), 1000);
      this.reset();
      queueMicrotask(() => this.sync());
    }

    header() {
      const projects = document.getElementById("project-header-row");
      this.projectAdd = UI.button("Add project or domain", "add", () => this.popup.adds(this.projectAdd));
      this.projectAdd.setAttribute("aria-haspopup", "true");
      this.domains = UI.mount("at-domain-row");
      const field = UI.element("div", "header-picker-field");
      this.domainButton = UI.button("Choose domain", null, () => this.popup.domains(this.domainButton), "at-dropdown");
      this.domainButton.setAttribute("aria-haspopup", "true");
      this.domainLabel = UI.element("span", "header-picker-label");
      const projectLabel = document.getElementById("project-select-label");
      if (projectLabel) {
        this.domainLabel.style.color = projectLabel.style.color;
        const observer = new MutationObserver(() => {
          this.domainLabel.style.color = projectLabel.style.color;
        });
        observer.observe(projectLabel, {attributeFilter: ["style"]});
      }
      this.domainButton.append(this.domainLabel, UI.icon("chevron-down"));
      field.append(this.domainButton);
      this.domains.append(UI.element("span", "at-domain-separator", "/"), field);
      projects?.append(this.domains, this.projectAdd);
    }

    setSearchOpen(open, focus = true) {
      this.searchBox.hidden = !open;
      this.searchButton.setAttribute("aria-expanded", String(open));
      this.searchButton.setAttribute("aria-pressed", String(open));
      const label = open ? "Close request search" : "Search requests";
      this.searchButton.setAttribute("aria-label", label);
      this.searchButton.title = open ? label : (this.at.app?.shortcutTitle?.(label, "open-terminal-search") || label);
      this.searchButton.querySelector(".codicon").className = `codicon ${open ? "codicon-close" : "codicon-search"}`;
      if (!open && this.search.value) {
        this.search.value = "";
        this.requestSearch.input();
      }
      if (focus) (open ? this.search : this.searchButton).focus({preventScroll: true});
    }

    showStats(visible) {
      this.statsHidden = !visible;
      this.stats.classList.toggle("on", visible);
      this.stats.setAttribute("aria-pressed", String(visible));
      this.stats.title = visible ? "Hide task scheduling" : "Show task scheduling";
      this.stats.setAttribute("aria-label", this.stats.title);
      this.tree.classList.toggle("at-hide-stats", !visible);
    }

    reset() {
      this.project = this.at.project;
      this.deferred = false;
      this.drag.end();
      this.popup.close();
      this.infoDialog?.close();
      this.usage.entries.clear();
      this.active = false;
      this.showStats(false);
      this.picked = new Set();
      this.anchorId = null;
      this.domain = ".";
      this.focus = this.pending = null;
      this.search.value = this.error.textContent = "";
      this.requestSearch.reset();
      this.setSearchOpen(false, false);
      this.rows = new Map();
      this.observed = new Map();
      this.loadExpansion();
      this.folds = new Map();
      this.lastSelected = null;
      this.tree.replaceChildren();
      this.root.parentElement.scrollTop = 0;
    }

    expansionKey() { return `agentoon.sidebar.expansion.${encodeURIComponent(this.project)}`; }

    loadExpansion() {
      this.expanded = new Set();
      this.savedFolds = new Map();
      this.restoredSelection = undefined;
      if (!this.project) return;
      try {
        const saved = JSON.parse(localStorage.getItem(this.expansionKey()) || "null");
        if (!saved) return;
        if (Array.isArray(saved.expanded)) this.expanded = new Set(saved.expanded.filter(id => typeof id === "string"));
        if (Array.isArray(saved.folds)) this.savedFolds = new Map(saved.folds.filter(entry =>
          Array.isArray(entry) && typeof entry[0] === "string" && typeof entry[1] === "boolean"));
        this.restoredSelection = saved.selected;
      } catch { /* Browser storage may be unavailable. */ }
    }

    saveExpansion() {
      if (!this.project) return;
      for (const [parent, folds] of this.folds) {
        for (const [kind, fold] of folds) this.savedFolds.set(JSON.stringify([parent, kind]), fold.expanded);
      }
      try {
        localStorage.setItem(this.expansionKey(), JSON.stringify({selected: this.at.selected,
          expanded: [...this.expanded], folds: [...this.savedFolds]}));
      } catch { /* Browser storage may be unavailable. */ }
    }

    sync() {
      if (this.project !== this.at.project) this.reset();
      if (this.drag.source) this.deferred = true;
      else this.render(true);
    }

    refreshIndicators() {
      if (document.hidden || !this.tree.isConnected || !this.activity) return;
      this.activity.refresh(this.at.app);
      for (const row of this.rows.values()) if (row.row.isConnected) row.indicators();
    }

    clearPicked() {
      this.anchorId = null;
      if (!this.picked.size) return;
      this.picked.clear();
      for (const row of this.rows.values()) if (row.row.isConnected) row.select();
    }

    pick(id, event) {
      const toggle = event.metaKey || event.ctrlKey;
      if (!toggle && !event.shiftKey) {
        this.clearPicked();
        this.anchorId = id;
        return false;
      }
      event.preventDefault();
      const ids = [...this.tree.querySelectorAll(".at-row[data-task-id]")]
        .map(row => row.dataset.taskId).filter(key => this.model.items.get(key)?.status !== "done");
      const end = ids.indexOf(id);
      if (end < 0) return true;
      const start = ids.indexOf(this.anchorId ?? (event.shiftKey ? this.at.selected : null));
      if (event.shiftKey && start >= 0) {
        if (!toggle) this.picked.clear();
        for (const key of ids.slice(Math.min(start, end), Math.max(start, end) + 1)) this.picked.add(key);
      } else {
        if (!this.picked.size && start >= 0) this.picked.add(this.anchorId);
        if (this.picked.has(id)) this.picked.delete(id);
        else this.picked.add(id);
        this.anchorId = id;
      }
      for (const row of this.rows.values()) if (row.row.isConnected) row.select();
      return true;
    }

    revealSelection() {
      const {selected} = this.at;
      if (this.lastSelected === selected) return false;
      if (selected && !this.model.items.has(selected)) return false;
      this.lastSelected = selected;
      const restored = this.restoredSelection === selected;
      this.restoredSelection = undefined;
      if (restored) return false;
      let changed = false;
      const path = new Set();
      for (let id = selected; id !== this.focus && !path.has(id); id = this.model.parents.get(id)) {
        if (!this.model.parents.has(id)) break;
        path.add(id);
        if (id !== selected && !this.expanded.has(id)) {
          changed = true;
          this.expanded.add(id);
        }
        const kind = this.model.partition(this.model.items.get(id));
        if (kind !== "open" || this.model.parents.get(id) === this.focus) {
          const fold = this.fold(this.model.parents.get(id), kind);
          if (!fold.expanded) changed = true;
          fold.expanded = true;
        }
      }
      this.saveExpansion();
      return changed;
    }

    selection() {
      if (!this.model) return;
      const changed = this.lastSelected !== this.at.selected;
      if (this.revealSelection()) this.render();
      else for (const row of this.rows.values()) if (row.row.isConnected) row.select();
      if (changed) this.scrollToSelection();
    }

    scrollToSelection() {
      const row = this.rows.get(this.at.selected)?.row;
      if (row?.isConnected) row.scrollIntoView({block: "nearest", inline: "nearest"});
    }

    goTo(id) {
      if (this.at.selected !== id || this.at.app?.activeFileKey != null) this.at.select(id);
      this.drill(id);
    }

    openTab(id) {
      const url = new URL("/p/" + encodeURIComponent(this.at.project), location.href);
      url.searchParams.set("task", id);
      url.searchParams.set("focus", id);
      window.open(url.href, "_blank", "noopener");
    }

    chooseDomain(domain) {
      if (this.domain !== domain) {
        for (const row of this.rows.values()) row.creator.replaceChildren();
        for (const folds of this.folds.values()) {
          for (const fold of folds.values()) fold.creator?.replaceChildren();
        }
        this.domain = domain;
      }
      this.drill(null, true);
    }

    drill(id, reset = false) {
      const changed = id !== this.focus;
      if (!changed && !reset) return;
      if (id && !this.at.items.some(item => item.id === id)) return;
      this.focus = id;
      this.lastSelected = null;
      this.search.value = "";
      this.root.parentElement.scrollTop = 0;
      this.render();
      (this.crumbs.lastElementChild || (this.searchBox.hidden ? this.searchButton : this.search)).focus({preventScroll: true});
      if (changed) window.dispatchEvent(new CustomEvent("at:drill", {detail: {id}}));
    }

    create(parent, container, status = this.model.items.get(parent)?.status === "backlog" ? "backlog" : "active") {
      const form = this.at.tickets?.create?.(parent, this.domain, container, status);
      form?.querySelector("input")?.focus();
    }

    writable() {
      const {project, app} = this.at;
      return !!project && !app?.readOnlyMode && (app?.projectSlug == null || app.projectSlug === project);
    }

    targetIds(row) {
      return row && this.picked.has(row.id) ? [...this.picked] : row ? [row.id] : [];
    }

    hint(button, action) {
      if (!action) return;
      const app = this.at.app;
      if (typeof app?.bindingFor !== "function" || typeof app?.bindingToDisplay !== "function" ||
          typeof app?.keybindingDefinitions !== "function" || app.touchMobileLayoutEnabled?.()) return;
      const binding = app.bindingFor(action);
      if (!binding) return;
      const display = app.bindingToDisplay(binding);
      button.append(UI.element("span", "at-shortcut-hint", display));
      button.title += ` (${display})`;
    }

    canRename(row) {
      return this.writable() && row.item.status !== "done" && !TaskTree.managed(row.item) && row.item.extra?.interactive !== false;
    }

    async rename(row) {
      if (!this.canRename(row)) return;
      const {project, at} = this;
      const oldTitle = row.item.title;
      const title = await window.TermdeckDialogs.prompt("Request title", oldTitle, {title: "Rename request", confirmLabel: "Rename"});
      if (title == null || !title.trim() || title.trim() === oldTitle || this.project !== project || at.project !== project ||
          row.item.title !== oldTitle || !this.canRename(row)) return;
      try {
        await at.api("tickets", {method: "PATCH", body: {id: row.id, title: title.trim()}});
        await at.refresh?.();
      } catch (error) {
        if (at.project === project) at.tickets?.report?.(error.message);
      }
    }

    firstSibling(row) {
      if (!row || !this.model) return null;
      const partition = this.model.partition(row.item);
      return this.model.branch(this.model.parents.get(row.id))[partition].find(item => this.model.siblings(row.item, item));
    }

    canMove(row) {
      const first = this.firstSibling(row);
      return this.writable() && !this.pending && !!first && first.id !== row.id;
    }

    moveToTop(row) {
      if (!this.canMove(row)) return;
      const order = this.model.reorder(row.item, this.firstSibling(row), false);
      if (order) void this.saveOrder(order);
    }

    newRequest() {
      const parent = this.model?.items.get(this.focus);
      if (!this.writable() || !this.at.tickets?.create || (parent && (parent.status === "done" || parent.extra?.interactive === false))) return false;
      const fold = this.fold(this.focus, "open");
      fold.expanded = true;
      this.saveExpansion();
      this.search.value = "";
      this.active = false;
      this.render();
      if (!fold.creator?.isConnected) return false;
      this.create(this.focus, fold.creator, "active");
      return true;
    }

    showInfo(row) {
      this.infoDialog?.close();
      const {project, usage} = this;
      const item = row.item;
      const dialog = UI.element("dialog", "at-request-info-dialog at-done-dialog at-dialog");
      this.infoDialog = dialog;
      dialog.setAttribute("aria-label", "Request info");
      const heading = UI.element("h2", "", "Request info");
      const title = UI.element("p", "at-info-title", item.title);
      const meta = UI.element("dl", "at-info-meta");
      for (const [label, value] of [["Request ID", row.id], ["Project", project], ["Status", item.status?.replaceAll("_", " ")],
        ["Type", row.kind.isConnected ? row.kind.title : null]]) {
        if (value) meta.append(UI.element("dt", "", label), UI.element("dd", "", value));
      }
      const detail = UI.element("div", "at-info-usage", "Loading usage…");
      detail.setAttribute("aria-live", "polite");
      const actions = UI.element("div", "at-ticket-actions");
      const close = UI.button("Close", null, () => dialog.close(), "at-info-close");
      close.textContent = "Close";
      actions.append(close);
      // What TermDeck's "Terminal info" showed, for the request's current session.
      const session = UI.element("dl", "at-info-meta at-info-session");
      session.hidden = true;
      dialog.append(heading, title, meta, session, UI.element("h3", "", "Request usage"), detail, actions);
      const sessions = this.at.sessions;
      if (sessions?.path) void this.at.api(sessions.path(row.id)).then(snapshot => {
        const record = snapshot?.session;
        if (!dialog.open || snapshot?.id !== row.id || this.at.project !== project || !record) return;
        const model = String(snapshot.model || "").replace(/^[^:]+:/, "");
        for (const [label, value] of [["Session ID", record.session_id],
          ["Agent", [record.agent_kind, model, snapshot.effort].filter(Boolean).join(" · ")],
          ["Conversation ID", record.agent_session_id], ["Started", record.created_at_est],
          ["Directory", record.cwd], ["Command", record.command]]) {
          if (value) session.append(UI.element("dt", "", label), UI.element("dd", label === "Command" ? "at-info-command" : "", value));
        }
        session.hidden = !session.childElementCount;
      }, () => {});
      dialog.addEventListener("keydown", event => event.stopPropagation());
      dialog.addEventListener("close", () => {
        dialog.remove();
        if (this.infoDialog === dialog) this.infoDialog = null;
      }, {once: true});
      document.body.append(dialog);
      dialog.showModal();
      close.focus();
      void usage.get(project, row.id).then(data => {
        if (dialog.open && this.project === project && this.at.project === project) detail.replaceChildren(RequestUsage.breakdown(data));
      });
    }

    // Request actions that move to another request or open the list leave Files first.
    static leavesFiles = new Set(["new-terminal", "open-terminal-search", "prev-terminal", "next-terminal",
      "at-new-child", "at-collapse", "at-expand", "at-collapse-all", "at-expand-all", "at-focus-list", "at-next-unread"]);

    shortcut(event, action = null) {
      const app = this.at.app;
      // Bindings with ⌘ / ⌃ / ⌥ work from the prompt and other fields too; plain keys stay with the field.
      const typing = !!event.target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"]), .monaco-editor, .xterm');
      const modified = event.metaKey || event.ctrlKey || event.altKey;
      if (event.defaultPrevented || event.isComposing || event.repeat || !app || !this.project ||
          document.querySelector('dialog[open], .td-modal-backdrop, #keys-backdrop:not(.hidden), #modal-backdrop:not(.hidden), #restart-modal-backdrop:not(.hidden)') ||
          (typing && !modified)) return false;
      action ||= app.bindingMap?.()[app.eventToBinding?.(event)];
      const focusedRow = this.rows.get(event.target?.closest?.(".at-row")?.dataset.taskId);
      const elsewhere = !focusedRow && !this.popup.taskRow && (app.activeFileKey != null || (app.sideView && app.sideView !== "terminals"));
      const leave = () => {
        if (!elsewhere) return;
        this.at.returnToTask();
        if (app.sideView && app.sideView !== "terminals") app.setSideView?.("terminals", false);
      };
      const candidate = this.popup.taskRow || focusedRow || this.rows.get(this.at.selected);
      const row = candidate?.row.isConnected ? candidate : null;
      const ids = !this.popup.taskRow && this.picked.size > 1 ? [...this.picked] : this.targetIds(row);
      const open = row?.item.status !== "done";
      const writable = this.writable();
      const selectedItem = this.at.item();
      let run;
      if (action === "new-terminal" && ids.length < 2) run = () => this.newRequest();
      else if (action === "open-terminal-search") run = () => this.setSearchOpen(true);
      else if (action === "recent-terminals" && app.openRecentTerminalsQuickOpen) run = () => app.openRecentTerminalsQuickOpen();
      else if (action === "at-next-question" && this.at.questions?.openNext) run = () => this.at.questions.openNext();
      else if (action === "at-focus-list") run = () => this.focusSelection();
      else if (action === "at-next-unread") run = () => this.nextUnread(!typing);
      else if (action === "at-collapse-all" || action === "at-expand-all") run = () => this.setTreeExpanded(null, action === "at-expand-all");
      else if (action === "at-conversation" && selectedItem) {
        const toggle = document.getElementById("at-conversation-toggle");
        if (toggle && !toggle.hidden && !toggle.disabled) run = () => { this.at.returnToTask(); toggle.click(); };
      }
      else if (["prev-terminal", "next-terminal"].includes(action) && ids.length < 2) run = () => {
        const entries = [...this.tree.querySelectorAll(".at-task-title")];
        if (!entries.length) return;
        const current = entries.indexOf(row?.title);
        const index = current < 0 ? 0 : (current + (action === "prev-terminal" ? -1 : 1) + entries.length) % entries.length;
        const next = entries[index];
        this.clearPicked();
        this.at.select(next.closest(".at-row").dataset.taskId);
        // From the prompt, typing continues there for the next request.
        if (!typing) next.focus({preventScroll: true});
        else this.scrollToSelection();
      };
      else if (ids.length && action === "close-item" && (ids.length > 1 || open) && writable && this.at.tickets?.markDone) run = () => this.at.tickets.markDone(ids.length > 1 ? ids : row.id);
      else if (row && ids.length === 1) {
        if (action === "session-info") run = () => this.showInfo(row);
        else if (action === "open-terminal-new-tab") run = () => this.openTab(row.id);
        else if (action === "rename-terminal" && this.canRename(row)) run = () => this.rename(row);
        else if (action === "move-active-to-top" && this.canMove(row)) run = () => this.moveToTop(row);
        else if (action === "open-move-menu" && writable && open && (this.at.tickets?.status || this.canMove(row))) run = () => {
          this.popup.task(row);
          this.popup.moveMenu?.show(true);
        };
        else if (action === "at-new-child" && writable && open && row.item.extra?.interactive !== false && this.at.tickets?.create) {
          run = () => this.newChild(row);
        }
        else if (action === "at-collapse" || action === "at-expand") run = () => this.setTreeExpanded(row.id, action === "at-expand");
        else if (action === "at-stop-all" && writable && this.at.tickets?.stopAll) {
          const running = this.runningIn(row.id);
          if (running.length) run = () => this.at.tickets.stopAll(row.id, running);
        }
        else if (["restart-terminal", "fork-terminal", "copy-session-id", "mark-terminal-unread", "at-start-fresh"].includes(action) && this.at.sessions?.menuAction) {
          run = () => this.at.sessions.menuAction(row.id, action);
        }
      }
      if (!run) return false;
      event.preventDefault();
      event.stopPropagation();
      this.popup.close(true);
      if (TaskSidebar.leavesFiles.has(action)) leave();
      run();
      return true;
    }

    // Titles of the requests in this tree whose agent session is running now: what Stop all would stop.
    runningIn(id) {
      const app = this.at.app;
      const children = new Map();
      for (const item of this.at.items) {
        if (!children.has(item.parent_id)) children.set(item.parent_id, []);
        children.get(item.parent_id).push(item);
      }
      const running = [];
      const seen = new Set();
      const stack = [this.at.item(id)].filter(Boolean);
      while (stack.length) {
        const item = stack.pop();
        if (seen.has(item.id)) continue;
        seen.add(item.id);
        const sid = item.extra?.coordinator || item.extra?.agent_terminal;
        const session = sid && app?.session?.(sid);
        if (item.extra?.is_live || (session && session.running !== false && !session.exited)) running.push(item.title || item.id);
        stack.push(...(children.get(item.id) || []));
      }
      return running;
    }

    newChild(row) {
      if (!this.expanded.has(row.id) && row.toggle && !row.toggle.hidden) {
        this.expanded.add(row.id);
        this.saveExpansion();
        this.render();
      }
      this.create(row.id, row.creator);
    }

    // ⌘⌥← / ⌘⌥→ fold or unfold the selected request and everything under it; with ⇧, every tree.
    setTreeExpanded(rootId, open) {
      if (!this.model) return;
      let target = rootId;
      if (target !== null) {
        const branch = this.model.branch(target);
        if (!branch.open.length && !branch.backlog.length && !branch.done.length) target = this.model.parents.get(target) ?? null;
        if (target === null) return;
      }
      const ids = [];
      const stack = target === null ? [...this.model.items.values()].filter(item => !this.model.parents.get(item.id)).map(item => item.id) : [target];
      const seen = new Set();
      while (stack.length) {
        const id = stack.pop();
        if (seen.has(id)) continue;
        seen.add(id);
        const {open: active, backlog, done} = this.model.branch(id);
        const children = [...active, ...backlog, ...done];
        if (!children.length) continue;
        ids.push(id);
        stack.push(...children.map(child => child.id));
      }
      for (const id of ids) {
        if (open) this.expanded.add(id);
        else this.expanded.delete(id);
      }
      this.saveExpansion();
      this.render();
      if (!open && target !== null && this.at.selected !== target && ids.includes(this.model.parents.get(this.at.selected) ?? "")) {
        this.rows.get(target)?.title.focus({preventScroll: true});
      }
    }

    // ⌥L and "Show this request in the list": the open request's row, unfolded and focused.
    focusSelection() {
      const app = this.at.app;
      if (app?.sideView && app.sideView !== "terminals") app.setSideView?.("terminals", false);
      if (app?.touchMobileLayoutEnabled?.() && app.setMobileSidebarCollapsed) app.setMobileSidebarCollapsed(false);
      if (this.model && this.at.selected) {
        this.lastSelected = null;
        if (this.revealSelection()) this.render();
      }
      const row = this.rows.get(this.at.selected);
      const target = row?.row.isConnected ? row.title : this.tree.querySelector(TaskSidebar.navigation) || this.search;
      target?.focus({preventScroll: true});
      this.scrollToSelection();
    }

    nextUnread(focus = true) {
      const app = this.at.app;
      if (!this.model || !app?.unreadSessions?.size) return;
      const unread = [...this.model.items.values()].filter(item => {
        const sid = TaskActivity.sessionId(item);
        return sid && app.unreadSessions.has(sid);
      }).map(item => item.id);
      if (!unread.length) return;
      const order = [...this.tree.querySelectorAll(".at-row[data-task-id]")].map(node => node.dataset.taskId);
      const rank = id => {
        const index = order.indexOf(id);
        return index < 0 ? order.length + unread.indexOf(id) : index;
      };
      unread.sort((a, b) => rank(a) - rank(b));
      const current = this.at.selected ? rank(this.at.selected) : -1;
      const next = unread.find(id => rank(id) > current) || unread[0];
      this.clearPicked();
      this.at.select(next);
      if (focus) this.focusSelection();
      else this.scrollToSelection();
    }

    keydown(event) {
      event.stopPropagation();
      if (this.shortcut(event) || event.defaultPrevented) return;
      if (event.target !== this.search && event.target.closest("input, textarea, select, [contenteditable]")) return;
      if (event.key === "Escape") {
        if (this.picked.size) this.clearPicked();
        else if (!this.searchBox.hidden) this.setSearchOpen(false);
        else if (this.focus) this.drill(this.model.items.get(this.focus).parent_id ?? null);
      } else if (event.target === this.search && !event.metaKey && !event.ctrlKey && !event.altKey && ["ArrowDown", "Enter"].includes(event.key)) {
        this.tree.querySelector(TaskSidebar.navigation)?.focus();
        event.preventDefault();
      } else if (!event.metaKey && !event.ctrlKey && !event.altKey && event.target.matches(TaskSidebar.navigation) && ["ArrowDown", "ArrowUp"].includes(event.key)) {
        const entries = [...this.tree.querySelectorAll(TaskSidebar.navigation)];
        const index = entries.indexOf(event.target);
        entries[index + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
        event.preventDefault();
      }
    }

    breadcrumbs() {
      const path = new Set();
      this.model.markPath(this.focus, path);
      const items = [...path].reverse().map(id => this.model.items.get(id));
      const key = JSON.stringify(items.map(({id, title}) => [id, title]));
      if (this.path === key) return;
      this.path = key;
      this.crumbs.replaceChildren();
      if (!items.length) return;
      this.crumbs.append(UI.button("All requests", "list-tree", () => this.drill(null)));
      for (const item of items) {
        const crumb = UI.button(item.title, null, () => this.drill(item.id), "at-crumb");
        crumb.textContent = item.title;
        this.crumbs.append(UI.icon("chevron-right"), crumb);
      }
      this.crumbs.lastChild.setAttribute("aria-current", "page");
    }

    fold(parent, kind) {
      if (!this.folds.has(parent)) this.folds.set(parent, new Map());
      const folds = this.folds.get(parent);
      if (!folds.has(kind)) folds.set(kind, new TaskFold(this, parent, kind));
      return folds.get(kind);
    }

    branches(parent, depth) {
      const group = this.model.branch(parent);
      const nodes = [];
      const section = depth === 0 && !!this.project;
      for (const kind of Object.keys(TaskFold.labels)) {
        const items = group[kind];
        if (!items.length && (!section || kind === "done" || this.model.query || (kind === "backlog" && this.active))) continue;
        if (!section && kind === "open") {
          for (const item of items) nodes.push(this.branch(item, depth));
          continue;
        }
        const fold = this.fold(parent, kind);
        fold.update(items, section);
        if (section) nodes.push(...fold.section());
        else nodes.push(fold.button);
        if (fold.open) for (const item of items) nodes.push(this.branch(item, depth));
      }
      return nodes;
    }

    branch(item, depth) {
      let row = this.rows.get(item.id);
      if (!row) {
        row = new TaskRow(this, item.id);
        this.rows.set(item.id, row);
      }
      row.update(item, depth, this.model.branch(item.id));
      UI.reconcile(row.children, row.collapsed ? [] : this.branches(item.id, depth + 1));
      return row.node;
    }

    render(polling = false) {
      this.deferred = false;
      this.model = new TaskTree(this, polling);
      this.activity = this.model.activity;
      this.activity.refresh(this.at.app);
      if (this.focus && !this.model.items.has(this.focus)) return this.drill(null);
      const selectionChanged = this.lastSelected !== this.at.selected;
      this.revealSelection();
      const focused = document.activeElement;
      const scroll = this.root.parentElement.scrollTop;
      this.domainLabel.textContent = this.domain;
      this.domains.classList.toggle("at-all-domains", this.domain === ".");
      this.domainButton.title = this.domain === "." ? "All domains" : this.domain;
      this.domainButton.setAttribute("aria-label", "Choose domain: " + this.domainButton.title);
      this.projectAdd.disabled = !this.at.settings?.add;
      this.filter.setAttribute("aria-pressed", String(this.active));
      this.breadcrumbs();
      for (const id of this.rows.keys()) if (!this.model.items.has(id)) this.rows.delete(id);
      for (const id of this.folds.keys()) {
        if (id !== null && !this.model.items.has(id)) this.folds.delete(id);
      }
      const unloaded = !!this.project && (this.at.loadingRequests || !!this.at.ticketsError);
      const groups = unloaded ? [] : this.branches(this.focus, 0);
      UI.reconcile(this.tree, groups);
      const count = this.picked.size;
      for (const id of this.picked) {
        if (!this.rows.get(id)?.row.isConnected || this.model.items.get(id)?.status === "done") this.picked.delete(id);
      }
      if (count !== this.picked.size) {
        this.popup.close();
        for (const row of this.rows.values()) if (row.row.isConnected) row.select();
      }
      this.paintEmpty(unloaded);
      if (this.popup.anchor && !this.popup.anchor.isConnected) this.popup.close();
      if (focused?.isConnected && focused !== document.activeElement) focused.focus({preventScroll: true});
      this.root.parentElement.scrollTop = scroll;
      if (selectionChanged) this.scrollToSelection();
    }

    paintEmpty(unloaded) {
      const error = this.at.ticketsError;
      const key = !this.project ? "project" : unloaded ? (error ? "error:" + error : "loading")
        : this.tree.querySelector(".at-row") ? "" : this.model.query ? "query" : this.focus ? "focus" : this.active ? "active" : "none";
      this.empty.hidden = !key;
      if (this.emptyKey === key) return;
      this.emptyKey = key;
      this.empty.className = "header-picker-empty";
      this.empty.removeAttribute("aria-busy");
      if (key === "loading") {
        this.empty.className = "at-skeleton";
        this.empty.setAttribute("aria-busy", "true");
        this.empty.setAttribute("aria-label", "Loading requests");
        this.empty.replaceChildren(UI.element("span"), UI.element("span"), UI.element("span"));
        return;
      }
      this.empty.removeAttribute("aria-label");
      if (key.startsWith("error:")) {
        this.empty.className = "at-load-failed";
        const retry = UI.button("Retry", null, () => void this.at.refresh());
        retry.textContent = "Retry";
        this.empty.replaceChildren(UI.element("strong", "", "Could not load requests"),
          UI.element("span", "at-load-detail", error), retry);
        return;
      }
      if (key === "none") {
        this.empty.className = "at-empty-requests";
        const binding = this.at.app?.bindingFor?.("new-terminal");
        const keys = binding && this.at.app.bindingToDisplay ? this.at.app.bindingToDisplay(binding) : "";
        this.empty.replaceChildren(document.createTextNode("No requests yet" + (keys ? " — " : "")));
        if (keys) this.empty.append(UI.element("kbd", "", keys), document.createTextNode(" to create one"));
        return;
      }
      this.empty.textContent = {project: "Choose a project", query: "No matching requests", focus: "No child requests",
        active: "No active requests"}[key] || "";
    }

    async saveOrder(order) {
      this.pending = order;
      this.error.textContent = "";
      this.render();
      try {
        await this.at.api("preferences", {method: "PATCH", body: {order}});
        if (this.pending === order) await this.at.refresh?.();
      } catch (error) {
        if (this.pending === order) this.error.textContent = "Could not save request order: " + error.message;
      } finally {
        if (this.pending === order) {
          this.pending = null;
          this.render();
        }
      }
    }
  }

  window.addEventListener("at:ready", () => {
    const at = window.AT;
    const root = at?.mountSidebar?.();
    if (root) at.sidebar = new TaskSidebar(at, root);
  }, {once: true});
})();
