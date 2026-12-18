(() => {
  "use strict";

  class TaskTree {
    static managed(item) {
      return item.extra?.execution_only || ["code", "reader", "ops"].includes(item.extra?.kind ?? item.kind);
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
          const editing = row.creator.childElementCount || row.row.contains(document.activeElement);
          if (editing) this.markPath(id, this.visible);
          if (!this.query && (editing || id === at.selected)) this.markPath(id, this.keepOpen);
        }
        if (active && !this.working.has(id)) continue;
        if (this.query && ![item.title, id, item.summary, item.notes, item.tags]
          .some(text => text?.toLowerCase().includes(this.query))) continue;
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
      if (this.working.has(item.id)) return "open";
      return item.status === "done" || item.status === "backlog" ? item.status : "open";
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
      this.terminalMenu = null;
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
      this.panel.style.left = Math.max(6, Math.min(this.x, innerWidth - bounds.width - 6)) + "px";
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
      const nested = event.target.closest(".context-submenu-menu");
      const buttons = [...(nested || this.panel).querySelectorAll("button:enabled")]
        .filter(button => button.closest(".context-submenu-menu") === nested && button.getClientRects().length);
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
      const settings = this.view.at.settings;
      this.option("Project", "repo", () => settings?.add?.("project"));
      const domain = this.option("Domain folder", "folder", () => settings?.add?.("domain"));
      domain.disabled = !this.view.project;
      this.position();
      this.panel.querySelector("button:enabled")?.focus({preventScroll: true});
    }

    task(row, event) {
      const {id, item, more} = row;
      const {app, tickets, project} = this.view.at;
      const panel = this.open(more, event);
      if (!panel) return;
      panel.classList.add("at-task-menu");
      const open = item.status !== "done";
      const interactive = item.extra?.interactive !== false;
      const writable = project && !app?.readOnlyMode && (app?.projectSlug == null || app.projectSlug === project);
      this.option("Open in a new tab", "link-external", () => this.view.openTab(id));
      if (writable) {
        if (open && tickets?.markDone) {
          this.option("Mark done", "check", () => tickets.markDone(id));
        }
        if (open && tickets?.status) {
          if (item.status === "backlog") this.option("Move to active", "arrow-up", () => tickets.status(id, "in_progress"));
          else this.option("Move to backlog", "arrow-down", () => tickets.status(id, "backlog"));
        }
        if (open && interactive && tickets?.create) this.option("New child request", "add", () => this.view.create(id, row.creator));
        if (open && !item.eta_date && tickets?.edit) this.option("Set end date", "calendar", () => {
          const date = tickets.edit(id, more)?.querySelector("input[type=date]");
          date?.focus();
          date?.showPicker?.();
        });
        if (open && tickets?.status) {
          new TaskSubmenu(this, "Status", "pulse", () => this.statusOptions(row));
        }
      }
      this.terminal(id);
      panel.onscroll = () => this.submenu?.position();
      this.position();
      panel.querySelector("button:enabled")?.focus({preventScroll: true});
    }

    terminal(id) {
      const {sessions, project} = this.view.at;
      if (!sessions?.menu) return;
      const actions = sessions.menu(id);
      if (!actions) return;
      const panel = this.panel;
      this.terminalObserver = new MutationObserver(() => this.syncTerminal(panel, project, actions));
      this.terminalObserver.observe(actions, {childList: true, subtree: true, attributeFilter: ["hidden", "aria-hidden", "style", "class"]});
      this.syncTerminal(panel, project, actions);
    }

    static visibleAction(button, actions) {
      for (let node = button; node; node = node.parentElement) {
        if (node.matches('[hidden], [aria-hidden="true"], .hidden') ||
            node.style.display === "none" || node.style.visibility === "hidden") return false;
        if (node === actions) break;
      }
      return true;
    }

    syncTerminal(panel, project, actions) {
      if (panel !== this.panel || !panel.isConnected || this.view.at.project !== project) return;
      const available = [...actions.querySelectorAll("button")].some(button => SidebarPopup.visibleAction(button, actions));
      if (available && !this.terminalMenu) {
        this.terminalMenu = new TaskSubmenu(this, "Terminal", "terminal", () => actions);
      } else if (!available && this.terminalMenu) {
        const focused = this.terminalMenu.wrapper.contains(document.activeElement);
        this.terminalMenu.close();
        this.terminalMenu.wrapper.remove();
        this.terminalMenu = null;
        if (focused) panel.querySelector("button:enabled")?.focus();
      }
    }

    statusOptions(row) {
      const list = UI.element("div");
      for (const [status, label] of Object.entries({
        in_progress: "In progress", blocked: "Blocked",
      })) {
        if (row.item.status === "backlog" && status === "in_progress") continue;
        const option = this.option(label, null, () => void this.setStatus(row, status), list);
        if (row.item.status === status) option.setAttribute("aria-current", "true");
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

    option(label, icon, action, parent = this.panel) {
      const button = UI.button(label, icon, () => {
        this.close(true);
        action();
      }, "context-item");
      button.append(UI.element("span", "at-option-label", label));
      button.onpointermove = () => {
        if (parent === this.panel) this.submenu?.close();
      };
      parent.append(button);
      return button;
    }
  }

  class TaskSubmenu {
    constructor(popup, label, icon, content) {
      this.popup = popup;
      this.content = content;
      this.wrapper = UI.element("div", "context-submenu");
      this.trigger = UI.button(label, icon, () => this.show(true), "context-item");
      this.trigger.setAttribute("aria-haspopup", "true");
      this.trigger.setAttribute("aria-expanded", "false");
      const arrow = UI.icon("chevron-right");
      arrow.classList.add("context-submenu-arrow");
      this.trigger.append(label, arrow);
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
    static labels = {backlog: "Backlog", done: "Done"};

    constructor(view, kind) {
      this.view = view;
      this.kind = kind;
      this.expanded = false;
      this.button = UI.button("", "chevron-right", () => this.toggle(), "at-fold-toggle at-" + kind + "-toggle");
      this.text = document.createTextNode("");
      this.button.append(this.text);
      this.button.onkeydown = event => this.keydown(event);
    }

    update(items) {
      this.first = items[0].id;
      const label = TaskFold.labels[this.kind] + " (" + items.length + ")";
      if (this.text.data !== label) {
        this.text.data = this.button.title = label;
        this.button.setAttribute("aria-label", label);
      }
      if (items.some(item => this.view.model.keepOpen.has(item.id))) this.expanded = true;
      this.open = !!this.view.model.query || this.expanded;
      this.button.setAttribute("aria-expanded", String(this.open));
      this.button.disabled = !!this.view.model.query;
      return this.button;
    }

    toggle() {
      this.expanded = !this.expanded;
      this.view.render();
    }

    keydown(event) {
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

  class TaskRow {
    static kinds = {code: ["code", "Coder request"], reader: ["book", "Reader request"], ops: ["tools", "DevOps request"]};

    constructor(view, id) {
      this.view = view;
      this.id = id;
      this.node = UI.element("div", "at-branch");
      this.row = UI.element("div", "at-row session-item");
      this.row.dataset.taskId = id;
      this.creator = UI.element("div", "at-creator");
      this.dot = UI.element("span", "status-dot");
      this.dot.setAttribute("aria-hidden", "true");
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
      const activate = () => {
        const {at} = view;
        const alreadySelected = at.selected === id;
        at.select(id);
        if (alreadySelected && at.sessions?.entry) at.sessions.refreshSelection?.({leaveHistory: true});
        if (this.collapsed) this.expand();
      };
      this.title = UI.button("", null, activate, "at-task-title session-title");
      this.text = document.createTextNode("");
      this.title.append(this.text);
      this.blocked = UI.element("span", "at-blocked codicon codicon-circle-slash");
      this.blocked.setAttribute("role", "img");
      this.kind = UI.element("span", "at-kind codicon");
      this.kind.setAttribute("role", "img");
      this.meta = UI.element("div", "at-meta");
      this.add = UI.button("New child request", "add", () => view.create(id, this.creator));
      this.add.classList.add("at-add");
      this.more = UI.button("More actions", "more", () => view.popup.task(this));
      this.more.setAttribute("aria-haspopup", "true");
      this.row.append(this.dot, this.title, this.meta, this.add, this.more, this.toggle);
      this.node.append(this.row, this.creator);
      this.title.onkeydown = event => this.keydown(event);
      this.row.ondblclick = event => {
        if (this.onSurface(event)) view.goTo(id);
      };
      this.row.oncontextmenu = event => {
        event.preventDefault();
        if (!view.drag.held) view.popup.task(this, event);
      };
      this.row.onpointerdown = event => {
        if (this.onSurface(event)) view.drag.start(this, event);
      };
      this.row.onclick = event => { if (this.onSurface(event)) activate(); };
    }

    onSurface(event) {
      return event.target === this.title || !event.target.closest("button, input, select, textarea, a");
    }

    expand() {
      const {expanded} = this.view;
      if (expanded.has(this.id)) expanded.delete(this.id);
      else expanded.add(this.id);
      const fromSummary = this.summary === document.activeElement;
      this.view.render();
      if (fromSummary) this.toggle.focus({preventScroll: true});
    }

    keydown(event) {
      const {key} = event;
      if (key === "ArrowRight") {
        if (this.collapsed) this.expand();
        else this.children.querySelector(TaskSidebar.navigation)?.focus();
      } else if (key === "ArrowLeft") {
        if (!this.collapsed && !this.toggle.disabled) this.expand();
        else {
          const {model} = this.view;
          const kind = model.partition(this.item);
          if (!model.query && kind !== "open") this.view.fold(model.parents.get(this.id), kind).button.focus();
          else this.node.parentElement.closest(".at-branch")?.querySelector(".at-task-title")?.focus();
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
        if (this.names.textContent !== names) this.names.textContent = names;
        this.summary.title = names;
        this.summary.setAttribute("aria-label", label + ": " + names);
      }
      UI.reconcile(this.stack, [this.rule, this.collapsed ? this.summary : this.children]);
    }

    update(item, depth, children) {
      this.item = item;
      const {extra, title, status} = item;
      const {at} = this.view;
      this.updateStack(children);
      this.node.classList.toggle("terminal-group", depth === 0);
      if (this.text.data !== title) this.text.data = title;
      this.title.setAttribute("aria-label", title);
      const [kindIcon, kindLabel] = TaskRow.kinds[extra?.kind ?? item.kind] || [];
      if (kindIcon) {
        this.kind.className = "at-kind codicon codicon-" + kindIcon;
        this.kind.title = kindLabel;
        this.kind.setAttribute("aria-label", kindLabel);
        if (this.kind.previousSibling !== this.title) this.title.after(this.kind);
      } else this.kind.remove();
      const reason = this.view.model.blockedReason(item);
      if (reason) {
        this.blocked.title = reason;
        this.blocked.setAttribute("aria-label", reason);
        if (!this.blocked.parentNode) (kindIcon ? this.kind : this.title).after(this.blocked);
      } else this.blocked.remove();
      this.row.title = this.title.title = [title, status === "blocked" ? reason : status?.replaceAll("_", " "),
        this.view.activity.work.has(this.id) && "Working", extra?.updates?.[0]?.text].filter(Boolean).join("\n");
      this.add.hidden = extra?.interactive === false || status === "done";
      this.add.disabled = !at.tickets?.create;
      for (const button of [this.add, this.more]) button.setAttribute("aria-label", button.title + ": " + title);
      if (!this.meta.contains(document.activeElement)) {
        const metadata = at.tickets?.metadata?.(item);
        if (metadata && !metadata.isEqualNode(this.meta.firstChild)) this.meta.replaceChildren(metadata);
      }
      this.select();
    }

    indicators() {
      const {app} = this.view.at;
      const {activity} = this.view;
      const sid = TaskActivity.sessionId(this.item);
      const attention = !!this.title.querySelector(".at-question-mark") || !!(sid && app?.attentionSessions?.has(sid));
      const processing = !attention && activity.work.has(this.id);
      const unread = !attention && !processing && !!(sid && app?.unreadSessions?.has(sid));
      const kind = this.item.extra?.agent_kind;
      const identity = (kind === "codex" || kind === "claude") && app?.terminalIconEnabledForAgent?.(kind)
        && app.terminalTypeIcon ? kind : null;
      if (identity !== this.identity) {
        this.identity = identity;
        this.provider?.remove();
        this.provider = identity ? app.terminalTypeIcon({agent_kind: identity}) : null;
        if (this.provider) this.dot.after(this.provider);
        this.row.classList.toggle("terminal-icons-hidden", !this.provider?.classList.contains("on"));
      }
      this.dot.classList.toggle("attention", attention);
      this.dot.classList.toggle("processing", processing);
      this.dot.classList.toggle("unread", unread);
      this.dot.classList.toggle("idle", !attention && !processing && !unread);
      this.provider?.classList.toggle("terminal-status-active", processing || unread);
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
      this.row.classList.toggle("active", selected);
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

  class TaskSidebar {
    static navigation = ".at-task-title, .at-fold-toggle:enabled";

    constructor(at, root) {
      this.at = at;
      this.root = root;
      this.popup = new SidebarPopup(this);
      this.header();
      this.tools = UI.mount("at-tools");
      const box = UI.search("Search requests");
      this.search = box.querySelector("input");
      this.search.oninput = () => this.render();
      this.filter = UI.button("Active only", "pulse", () => {
        this.active = !this.active;
        this.render();
      });
      this.stats = UI.button("Hide request stats", "eye", () => this.showStats(this.statsHidden));
      this.add = UI.button("New request", "add", () => this.create(this.focus, this.creator));
      this.tools.append(box, this.stats, this.filter, this.add);
      this.crumbs = UI.element("nav", "at-crumbs");
      this.crumbs.setAttribute("aria-label", "Request path");
      this.creator = UI.element("div", "at-creator");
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
      root.append(this.tools, this.crumbs, this.creator, this.error, this.tree, this.empty);
      const insights = UI.mount("at-insights");
      if (this.projectAdd.parentNode) this.projectAdd.parentNode.append(insights);
      else root.append(insights);
      const native = document.getElementById("settings-gear");
      if (native) native.before(UI.mount("at-settings"));
      else root.append(UI.mount("at-settings"));
      this.drag = new SiblingDrag(this);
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

    showStats(visible) {
      this.statsHidden = !visible;
      this.stats.classList.toggle("on", !visible);
      this.stats.setAttribute("aria-pressed", String(!visible));
      this.stats.title = visible ? "Hide request stats" : "Show request stats";
      this.stats.setAttribute("aria-label", this.stats.title);
      this.stats.replaceChildren(UI.icon(visible ? "eye" : "eye-closed"));
      this.tree.classList.toggle("at-hide-stats", !visible);
    }

    reset() {
      this.project = this.at.project;
      this.deferred = false;
      this.drag.end();
      this.popup.close();
      this.active = false;
      this.showStats(true);
      this.domain = ".";
      this.focus = this.pending = null;
      this.search.value = this.error.textContent = "";
      this.rows = new Map();
      this.observed = new Map();
      this.expanded = new Set();
      this.folds = new Map();
      this.lastSelected = null;
      this.creator.replaceChildren();
      this.tree.replaceChildren();
      this.root.parentElement.scrollTop = 0;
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

    revealSelection() {
      const {selected} = this.at;
      if (this.lastSelected === selected) return false;
      if (selected && !this.model.items.has(selected)) return false;
      this.lastSelected = selected;
      let changed = false;
      const path = new Set();
      for (let id = selected; id !== this.focus && !path.has(id); id = this.model.parents.get(id)) {
        if (!this.model.parents.has(id)) break;
        path.add(id);
        if (!this.expanded.has(id)) changed = true;
        this.expanded.add(id);
        const kind = this.model.partition(this.model.items.get(id));
        if (kind !== "open") {
          const fold = this.fold(this.model.parents.get(id), kind);
          if (!fold.expanded) changed = true;
          fold.expanded = true;
        }
      }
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
      this.creator.replaceChildren();
      this.root.parentElement.scrollTop = 0;
      this.render();
      (this.crumbs.lastElementChild || this.search).focus({preventScroll: true});
      if (changed) window.dispatchEvent(new CustomEvent("at:drill", {detail: {id}}));
    }

    create(parent, container) {
      const form = this.at.tickets?.create?.(parent, this.domain, container);
      form?.querySelector("input")?.focus();
    }

    keydown(event) {
      event.stopPropagation();
      if (event.key === "Escape") {
        if (this.search.value) {
          this.search.value = "";
          this.render();
          this.search.focus();
        } else if (this.focus) this.drill(this.model.items.get(this.focus).parent_id ?? null);
      } else if (event.target === this.search && ["ArrowDown", "Enter"].includes(event.key)) {
        this.tree.querySelector(TaskSidebar.navigation)?.focus();
        event.preventDefault();
      } else if (event.target.matches(TaskSidebar.navigation) && ["ArrowDown", "ArrowUp"].includes(event.key)) {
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
      if (!folds.has(kind)) folds.set(kind, new TaskFold(this, kind));
      return folds.get(kind);
    }

    branches(parent, depth) {
      const group = this.model.branch(parent);
      const nodes = group.open.map(item => this.branch(item, depth));
      for (const kind of Object.keys(TaskFold.labels)) {
        const items = group[kind];
        if (!items.length) continue;
        const fold = this.fold(parent, kind);
        nodes.push(fold.update(items));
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
      const parent = this.model.items.get(this.focus);
      this.add.hidden = !!parent && (parent.extra?.interactive === false || parent.status === "done");
      this.add.disabled = !this.project || !this.at.tickets?.create;
      this.add.title = this.focus ? "New child request" : "New request";
      this.add.setAttribute("aria-label", this.add.title);
      this.breadcrumbs();
      for (const id of this.rows.keys()) if (!this.model.items.has(id)) this.rows.delete(id);
      for (const id of this.folds.keys()) {
        if (id !== null && !this.model.items.has(id)) this.folds.delete(id);
      }
      const groups = this.branches(this.focus, 0);
      UI.reconcile(this.tree, groups);
      this.empty.hidden = !!groups.length;
      this.empty.textContent = this.project ? this.focus ? "No child requests" : "No requests" : "Choose a project";
      if (this.popup.anchor && !this.popup.anchor.isConnected) this.popup.close();
      if (focused?.isConnected && focused !== document.activeElement) focused.focus({preventScroll: true});
      this.root.parentElement.scrollTop = scroll;
      if (selectionChanged) this.scrollToSelection();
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
