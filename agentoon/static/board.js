class TaskBoard {
  constructor() {
    this.defaultView = "wall";
    this.domain = new URLSearchParams(location.search).get("domain") || "";
    this.rows = [];
    this.answers = new Map();
    this.drafts = new Map();
    this.activityExpanded = new Set();
    this.chat = typeof window.TaskChat === "function" ? new window.TaskChat(this) : null;
    this.dialog = this.get("editor");
    this.get("close").onclick = () => this.dialog.close();
    this.get("history").onclick = () => this.edit("history");
    this.get("form").onsubmit = event => this.submit(event);
    this.makeDrawer();
  }

  makeDrawer() {
    this.drawer = this.node("aside", "", "agent-drawer");
    this.drawer.hidden = true;
    this.drawer.setAttribute("aria-label", "Agent details");
    const heading = this.node("header", "", "agent-drawer-heading");
    this.drawerTitle = this.node("strong");
    const close = this.button("×", () => this.closeDrawer(), "agent-drawer-close");
    close.setAttribute("aria-label", "Close agent details");
    heading.append(this.drawerTitle, close);
    this.drawerMessage = this.node("p", "", "agent-drawer-message");
    this.drawerFrame = null;
    this.drawer.append(heading, this.drawerMessage);
    document.body.append(this.drawer);
    this.drawer.addEventListener("click", event => event.stopPropagation());
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !this.drawer.hidden) {
        event.preventDefault(); event.stopPropagation(); this.closeDrawer();
      }
    }, true);
    window.addEventListener("message", event => this.drawerMessageEvent(event));
  }

  closeDrawer() {
    this.drawer.hidden = true;
    this.drawer.classList.remove("workspace-ready");
    this.drawerState = null;
    this.drawerFrame?.remove();
    this.drawerFrame = null;
    for (const element of this.drawerBackground || []) element.inert = false;
    const trigger = document.querySelector(`[data-agent-task="${CSS.escape(this.drawerReturnName || "")}"]`) || this.drawerReturn;
    trigger?.focus({preventScroll:true});
    if (this.drawerScroll != null) window.scrollTo(0, this.drawerScroll);
  }

  agentButton(item) {
    const button = this.button("", event => {
      event.stopPropagation(); this.chat?.toggle(item, button);
    }, "agent-details-button");
    button.setAttribute("aria-label", "Task chat: " + (item.title || item.id));
    button.title = this.chat ? "Task chat" : "Task chat unavailable";
    button.disabled = !this.chat;
    button.dataset.agentTask = item.extra.name;
    button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 4h16v12H9l-5 4z"/></svg>';
    return button;
  }

  openDrawer(item, trigger) {
    const task = item.extra;
    let origin = this.deck.url;
    let allowed = false;
    try {
      const url = new URL(origin);
      allowed = /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(origin) && Number(origin.split(":").pop()) > 0 &&
        Number(origin.split(":").pop()) <= 65535 && url.protocol === "http:" && url.hostname === "127.0.0.1";
      origin = url.origin;
    } catch (_) { allowed = false; }
    allowed = allowed && !!this.registrationName && this.deck.online;
    this.drawerReturn = trigger;
    this.drawerReturnName = trigger === this.get("workspace") ? "" : task.name;
    this.drawerScroll = window.scrollY;
    this.drawerBackground = [...document.body.children].filter(element => element !== this.drawer && element.tagName !== "SCRIPT");
    for (const element of this.drawerBackground) element.inert = true;
    this.drawerTitle.textContent = item.title || item.id;
    this.drawer.hidden = false;
    this.drawerMessage.textContent = allowed ? "" : "TermDeck workspace is unavailable or this project is not registered.";
    this.drawerFrame?.remove();
    const frame = this.node("iframe");
    frame.title = "TermDeck workspace";
    frame.referrerPolicy = "origin";
    frame.hidden = !allowed;
    frame.onerror = () => {
      if (this.drawerFrame === frame && !this.drawer.hidden) {
        this.drawer.classList.remove("workspace-ready"); frame.hidden = true;
        this.drawerMessage.textContent = "Agent viewer is unavailable.";
      }
    };
    this.drawerFrame = frame;
    this.drawer.append(frame);
    this.drawerState = allowed ? Object.defineProperty(
      {name:task.name, origin, frame, registration:this.registrationName, loaded:false, loading:false, before:null, hasMore:false, generation:0, ready:false},
      "openedName", {value:task.name, enumerable:true}
    ) : null;
    if (allowed) frame.src = origin + "/p/" + encodeURIComponent(this.registrationName) + "?agentoon=1";
    this.drawer.querySelector("button").focus({preventScroll:true});
  }

  drawerContext(state) {
    const byId = new Map(this.items.map(item => [item.id, item]));
    if (!this.items.some(item => item.extra.name === state.name)) return null;
    const included = new Set();
    const workingNames = new Set(this.items.flatMap(item => (item.extra.working_agents || []).map(agent => agent.name)));
    const running = new Set(this.deck.running || []);
    const sessions = new Map();
    for (const item of this.items) {
      const extra = item.extra;
      const group = !item.parent_id && extra.owner === "." ? this.deck.groups[extra.name.split("/").pop()] : null;
      const session = [extra.agent_terminal, extra.coordinator, group].find(id => id && running.has(id)) || null;
      sessions.set(item.id, session);
      if (extra.name !== state.openedName && extra.name !== state.name &&
          !["active", "running"].includes(extra.status) && !workingNames.has(extra.name) && !session && !extra.has_history) continue;
      let current = item;
      while (current && !included.has(current.id)) {
        included.add(current.id);
        current = byId.get(current.parent_id);
      }
    }
    const tasks = this.items.filter(item => included.has(item.id)).map(item => {
      const extra = item.extra;
      const parent = byId.get(item.parent_id);
      return {name:extra.name, parent:parent?.extra.name || null, title:item.title, kind:extra.kind, status:extra.status,
        session_id:sessions.get(item.id), owner_root:extra.owner_root, has_history:!!extra.has_history, updated_at:item.last_updated_est};
    });
    return {type:"agentoon-context", project:this.registrationName, opened:state.openedName, selected:state.name, tasks};
  }

  sendDrawerContext(state) {
    const context = this.drawerContext(state);
    if (!context || state.registration !== this.registrationName) {
      state.generation++; state.loading = false; state.loaded = false;
      this.drawer.classList.remove("workspace-ready"); state.frame.hidden = true;
      this.drawerMessage.textContent = "The selected task or project is no longer available.";
      return;
    }
    state.frame.contentWindow.postMessage(context, state.origin);
    const selected = context.tasks.find(task => task.name === state.name);
    const live = !!selected.session_id;
    if (state.live !== live) {
      state.generation++; state.loaded = false; state.loading = false; state.before = null; state.hasMore = false;
      state.live = live;
    }
    if (!live && !state.loaded && !state.loading) this.loadDrawerHistory(state, null);
  }

  async loadDrawerHistory(state, before) {
    const generation = state.generation;
    const name = state.name;
    state.loading = true;
    let page;
    try { page = await this.request("agent-history", {name, before}); }
    catch (error) { page = {turns:[], before:null, has_more:false, error:"Agent history is unavailable"}; }
    if (this.drawerState !== state || this.drawer.hidden || state.generation !== generation || state.name !== name || state.live) return;
    state.loading = false;
    if (!Array.isArray(page.turns) || !(page.before === null || (Number.isSafeInteger(page.before) && page.before >= 0)) ||
        typeof page.has_more !== "boolean" || (page.has_more && page.before === null) ||
        (before !== null && page.has_more && page.before >= before)) {
      page = {turns:[], before:null, has_more:false, error:"Agent history is unavailable"};
    }
    state.loaded = true; state.before = page.before; state.hasMore = page.has_more;
    state.frame.contentWindow.postMessage({type:"termdeck-history", name, ...page}, state.origin);
  }

  async drawerMessageEvent(event) {
    const state = this.drawerState;
    if (!state || event.origin !== state.origin || event.source !== state.frame.contentWindow) return;
    const data = event.data;
    if (!data || typeof data !== "object") return;
    if (data.type === "termdeck-back") { this.closeDrawer(); return; }
    if (data.type === "termdeck-ready") {
      state.generation++; state.loaded = false; state.loading = false; state.before = null; state.hasMore = false; state.live = undefined;
      state.ready = true; this.drawer.classList.add("workspace-ready"); this.sendDrawerContext(state); return;
    }
    if (!state.ready) return;
    if (data.type === "termdeck-select" && typeof data.name === "string") {
      const context = this.drawerContext(state);
      if (!context?.tasks.some(task => task.name === data.name)) return;
      if (state.name !== data.name) {
        state.name = data.name; state.generation++; state.loaded = false; state.loading = false; state.live = undefined;
      }
      this.sendDrawerContext(state);
    } else if (data.type === "termdeck-older" && data.name === state.name && !state.live && !state.loading && state.loaded && state.hasMore &&
               Number.isSafeInteger(data.before) && data.before >= 0 && data.before === state.before) {
      this.loadDrawerHistory(state, data.before);
    }
  }

  get(id) { return document.getElementById(id); }

  node(tag, text = "", cls = "") {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  }

  button(text, action, cls = "") {
    const el = this.node("button", text, cls);
    el.type = "button";
    el.onclick = action;
    return el;
  }

  async request(path, body, method="POST") {
    const url = new URL("/" + path, location.origin);
    const project = new URLSearchParams(location.search).get("project");
    if (project !== null) url.searchParams.set("project", project);
    const response = await fetch(url, body ? {
      method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    } : { cache: "no-store" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || response.statusText);
    return result;
  }

  mount(view) {
    this.view = view;
    window.addEventListener("beforeunload",event => {
      if (this.view.hasDraft() || [...this.drafts.values()].some(draft=>draft.previous !== draft.markdown)) {
        event.preventDefault();
        event.returnValue="";
      }
    });
    this.get("board").before(this.get("error"),this.get("questions"));
    this.get("btn-new").after(this.get("history"));
    this.get("history").after(this.get("workspace"));
    this.get("workspace").onclick = () => {
      const item = this.view.selected() || this.items?.find(candidate => candidate.extra.is_live) ||
        this.items?.find(candidate => ["active", "running"].includes(candidate.extra.status)) || this.items?.[0];
      if (!item) { this.get("error").textContent = "No task is available to open in TermDeck."; return; }
      this.openDrawer(item, this.get("workspace"));
    };
    this.get("topbar-tip").append(this.get("connection"));
    this.get("brand").before(this.get("project-picker"));
    this.get("project-picker").after(this.get("domain-navigation"));
    this.get("domain-navigation").after(this.get("header-add"));
    this.get("header-add").after(this.get("counts"));
    for (const kind of ["project", "domain"]) {
      this.get(kind + "-select").onclick = () => this.togglePicker(kind);
      this.bindPickerLabel(this.get(kind + "-current"), () => this.navigateDomain(kind === "project" ? "" : this.domain), () => this.togglePicker(kind));
    }
    this.get("header-add-btn").onclick = event => { event.stopPropagation(); const menu=this.get("header-add-menu"); const open=menu.hidden; this.closePickers(); menu.hidden=!open; this.get("header-add-btn").setAttribute("aria-expanded", String(open)); if (open) this.positionPicker(menu, event.currentTarget); };
    this.get("header-new-task").onclick = () => { this.closePickers(); this.create("backlog"); };
    this.get("header-register").onclick = () => this.registerProject();
    document.addEventListener("click", event => { if (!event.target.closest(".header-picker-field")) this.closePickers(); });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && ["project-menu", "domain-menu", "header-add-menu"].some(id => !this.get(id).hidden)) {
        const trigger = !this.get("project-menu").hidden ? "project-select" : !this.get("domain-menu").hidden ? "domain-select" : "header-add-btn";
        event.preventDefault(); event.stopImmediatePropagation(); this.closePickers(); this.get(trigger).focus();
      }
    }, true);
    this.refresh();
    const poll = () => { if (!document.hidden && !this.view.busy()) this.refresh(true); };
    setInterval(poll, 5000);
    document.addEventListener("visibilitychange", poll);
  }

  async update(payload) {
    try {
      await this.request("api/items",payload,"PATCH");
      this.signature = null;
    } catch (error) {
      this.get("error").textContent = error.message;
      throw error;
    }
  }

  async refresh(background = false) {
    if (background && this.token) return;
    const token = this.token = Symbol();
    const settingsRevision = this.settingsRevision || 0;
    try {
      const data = await this.request("api/items");
      if (token !== this.token || (background && this.view.busy())) return;
      const signature = JSON.stringify(data);
      if (signature === this.signature) return;
      this.get("error").textContent = "";
      this.deck = data.context.deck;
      this.projectName = data.context.project;
      this.registrationName = data.context.registration;
      this.domains = data.context.domains || [];
      this.renderDomains();
      this.projects = data.context.projects;
      const selector = this.get("project-select");
      this.get("project-current").textContent = data.context.project + (this.registrationName ? "" : " (unregistered)");
      this.get("project-current").title = this.registrationName || data.context.project + " (unregistered)";
      selector.title = this.registrationName || data.context.project + " (unregistered)";
      this.get("project-picker").hidden = false;
      this.rows = data.items.map(item => item.extra);
      this.items = data.items;
      if (this.drawerState?.ready) this.sendDrawerContext(this.drawerState);
      const title = data.context.project + " · Agentoon";
      document.title = title;
      document.querySelector("#brand h1").textContent = "Agentoon";
      const connection = this.get("connection");
      connection.textContent = this.deck.online ? "TermDeck" : "TermDeck offline";
      connection.className = this.deck.online ? "online" : "";
      const settings = settingsRevision === (this.settingsRevision || 0) && !this.settingsPending ? data.context.board_settings : null;
      this.view.setItems(data.items, data.context.storage_scope, settings);
      this.attention();
      this.signature = signature;
    } catch (e) {
      if (token === this.token) this.get("error").textContent = e.message;
    } finally {
      if (token === this.token) this.token = null;
    }
  }

  async updatePreferences(changes) {
    this.settingsRevision = (this.settingsRevision || 0) + 1;
    this.settingsPending = (this.settingsPending || 0) + 1;
    const operation = (this.settingsQueue || Promise.resolve()).catch(() => {}).then(() => this.request("board-settings", changes, "PATCH"));
    this.settingsQueue = operation;
    try { return await operation; }
    catch (error) { this.get("error").textContent = error.message; throw error; }
    finally { this.settingsPending--; this.signature = null; }
  }

  create(status, parent) {
    this.view.startDraft(status === "in_progress" ? "in_progress" : "backlog", parent);
  }

  navigateDomain(domain, task = null) {
    if (this.view.hasDraft()) return;
    const url = new URL(location.href);
    if (domain) url.searchParams.set("domain", domain); else url.searchParams.delete("domain");
    url.hash = task ? "#" + encodeURIComponent(task) : "";
    location.assign(url.href);
  }

  scopes(item) {
    return [...new Set([...(item.extra.packages || []), ...(item.extra.owner && item.extra.owner !== "." ? [item.extra.owner] : [])])];
  }

  matchesDomain(item) {
    return !this.domain || this.scopes(item).some(scope => scope === this.domain || scope.startsWith(this.domain + "/"));
  }

  renderDomains() {
    const selector = this.get("domain-select");
    selector.title = this.domain ? this.domain + (this.domains.includes(this.domain) ? "" : " (unavailable)") : "All domains";
    this.get("domain-current").textContent = this.domain ? this.domain.split("/").pop() + (this.domains.includes(this.domain) ? "" : " (unavailable)") : "All";
    this.get("domain-current").title = selector.title;
    const crumbs = this.get("domain-crumbs"); crumbs.replaceChildren();
    if (!this.domain) return;
    const parts = this.domain.split("/");
    for (let i = 0; i < parts.length - 1; i++) {
      const name = parts.slice(0, i + 1).join("/");
      if (!this.domains.includes(name)) continue;
      const ancestor = this.button(parts[i], () => this.navigateDomain(name), "domain-crumb");
      this.bindPickerLabel(ancestor, () => this.navigateDomain(name), () => this.togglePicker("domain"));
      ancestor.title = name;
      crumbs.append(ancestor, this.node("span", " › "));
    }
  }

  bindPickerLabel(button, single, open) {
    let timer;
    button.onclick = event => {
      event.stopPropagation();
      if (timer) { clearTimeout(timer); timer = null; open(); }
      else timer = setTimeout(() => { timer = null; single(); }, 300);
    };
    button.ondblclick = event => event.preventDefault();
  }

  closePickers() {
    for (const kind of ["project", "domain"]) {
      this.get(kind + "-menu").hidden = true;
      this.get(kind + "-select").setAttribute("aria-expanded", "false");
    }
    this.get("header-add-menu").hidden = true;
    this.get("header-add-btn").setAttribute("aria-expanded", "false");
  }

  positionPicker(menu, trigger) {
    const rect = trigger.getBoundingClientRect();
    menu.style.position = "fixed";
    menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - menu.offsetWidth - 8)) + "px";
    menu.style.top = Math.min(rect.bottom + 4, window.innerHeight - menu.offsetHeight - 8) + "px";
  }

  togglePicker(kind) {
    const menu = this.get(kind + "-menu"); const open = menu.hidden;
    this.closePickers(); if (!open) return;
    menu.hidden = false; this.get(kind + "-select").setAttribute("aria-expanded", "true");
    const search = this.node("input", "", "header-picker-search");
    search.type = "search"; search.placeholder = "Search"; search.setAttribute("aria-label", "Search " + kind + "s");
    const list = this.node("div", "", "header-picker-list"); list.setAttribute("role", "listbox");
    const choices = kind === "project" ? (this.projects || []).map(name => [name, name]) : [["All", ""], ...(this.domains || []).map(name => [name, name])];
    if (kind === "domain" && this.domain && !(this.domains || []).includes(this.domain)) choices.push([this.domain + " (unavailable)", this.domain]);
    const draw = () => {
      const query = search.value.toLowerCase(); list.replaceChildren();
      for (const [label, value] of choices.filter(([label]) => label.toLowerCase().includes(query))) {
        const option = this.button(label, () => {
          if (this.view.hasDraft()) return;
          if (kind === "domain") this.navigateDomain(value);
          else { const url = new URL(location.href); url.searchParams.set("project", value); url.searchParams.delete("domain"); url.hash = ""; location.assign(url.href); }
        }, "header-picker-option");
        if (kind === "domain" && value && !(this.domains || []).includes(value)) option.disabled = true;
        option.setAttribute("role", "option"); option.setAttribute("aria-selected", String(value === (kind === "project" ? this.registrationName : this.domain)));
        list.append(option);
      }
    };
    search.oninput = draw;
    search.onkeydown = event => { if (event.key === "ArrowDown") { event.preventDefault(); list.querySelector("button")?.focus(); } };
    list.onkeydown = event => { if (!["ArrowDown", "ArrowUp"].includes(event.key)) return; event.preventDefault(); const buttons=[...list.querySelectorAll("button")]; const index=buttons.indexOf(document.activeElement); buttons[Math.max(0, Math.min(buttons.length-1,index+(event.key === "ArrowDown" ? 1 : -1)))]?.focus(); };
    menu.replaceChildren(search, list); draw(); this.positionPicker(menu, this.get(kind + "-select")); search.focus();
  }

  async registerProject() {
    if (this.registering || this.view.hasDraft()) return;
    this.registering = true; this.get("header-register").disabled = true;
    try {
      const result = await this.request("pick-project", {});
      if (!result.cancelled) { const url=new URL(location.href); url.searchParams.set("project", result.name); url.searchParams.delete("domain"); url.hash=""; location.assign(url.href); }
      else this.closePickers();
    } catch (error) { this.get("error").textContent = error.message; }
    finally { this.registering = false; this.get("header-register").disabled = false; }
  }

  parentLink(item) {
    const parent = this.items.find(candidate => candidate.id === item.parent_id);
    if (!parent || !this.domain || this.matchesDomain(parent)) return null;
    const link = this.button("↳ " + (parent.title || parent.id), () => this.navigateDomain("", parent.id), "task-parent-link");
    link.title = "Open parent task"; return link;
  }

  scopeLabel(item) {
    const scopes = this.scopes(item).filter(scope => scope !== this.domain);
    if (!scopes.length) return null;
    const label = this.node("span", "", "task-scope");
    for (const [index, scope] of scopes.entries()) {
      if (index) label.append(document.createTextNode(" · "), this.node("wbr"));
      for (const [partIndex, part] of scope.split("/").entries()) {
        if (partIndex) label.append(document.createTextNode("/"), this.node("wbr"));
        label.append(this.node("span", part, "scope-part"));
      }
    }
    return label;
  }

  async saveDraft(description, status, parent, size, etaDate) {
    const payload = {description, status:status === "in_progress" ? "active" : "backlog", owner:this.domain || "."};
    if (parent) payload.parent = parent;
    if (size) payload.size = size;
    if (etaDate) payload.eta_date = etaDate;
    return this.request("api/items", payload);
  }

  canAdd(item) {
    return ["task","domain"].includes(item.extra.kind) && item.status !== "done";
  }

  actions(item) {
    const task = item.extra;
    const entries = [];
    if (task.has_plan || ["active","done"].includes(task.status)) entries.push(["Edit estimates", () => {
      document.querySelector(`[data-estimate-id="${CSS.escape(item.id)}"] .estimate-button`)?.click();
    }]);
    if (this.canAdd(item)) entries.push(["＋ Add task", () => this.create("backlog",item)]);
    if (task.interactive && task.has_plan && task.status !== "done" && !task.working_agents.length && !task.question) {
      for (const [status,label] of [["in_progress","Move to Tasks"],["blocked","Mark blocked"],["backlog","Move to Backlog"]]) {
        if (status !== item.status) entries.push([label,async () => {
          await this.update({id:item.id,status});
          await this.refresh();
        }]);
      }
    }
    return entries;
  }

  roleIcon(item, status) {
    const roles = {
      code: ["Coder", '<path d="M8 5 2 12l6 7M16 5l6 7-6 7M14 3l-4 18"/>'],
      reader: ["Reader", '<path d="M12 20c-3-3-6-3-10-2V4c4-1 7-1 10 2 3-3 6-3 10-2v14c-4-1-7-1-10 2ZM12 6v14"/>'],
      ops: ["Operations", '<path d="M14 6a6 6 0 0 0-7 7L2 18a2 2 0 0 0 3 3l5-5a6 6 0 0 0 7-7l-4 2-2-2 3-3Z"/>'],
    };
    const kind = item.extra?.kind;
    if (!Object.hasOwn(roles, kind)) return null;
    const [name, path] = roles[kind];
    const icon = this.node("span", "", "task-icon status-" + status);
    icon.setAttribute("role", "img");
    icon.setAttribute("aria-label", name + ": " + status);
    icon.title = name + ": " + status;
    icon.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
    return icon;
  }

  controls(item) {
    const task = item.extra;
    const actions = this.node("span","","task-controls");
    const name = task.name.split("/").pop();
    const sid = task.coordinator || (!item.parent_id && task.owner === "." ? this.deck.groups[name] : null);
    actions.append(this.estimateControl(item));
    actions.append(this.agentButton(item));
    if (!this.deck.links[sid] && task.interactive && task.status !== "done" && !task.working_agents.length) {
      const start = this.button("Start",()=>this.edit("start",task),"btn btn-sm");
      start.disabled = !this.deck.online;
      start.title = start.disabled ? "Start TermDeck to run tasks" : "Start an interactive coordinator";
      actions.append(start);
    }
    return actions;
  }

  estimateControl(item) {
    const anchor = this.node("span", "", "estimate-anchor pop-anchor");
    anchor.dataset.estimateId = item.id;
    const button = this.button("", () => {}, "estimate-button");
    const updateLabel = () => {
      button.textContent = taskEI(item).size;
      button.title = "Edit task size";
    };
    button.setAttribute("aria-label", "Edit size: " + (item.title || item.id));
    updateLabel(); anchor.append(button);
    attachPopover(anchor, menu => {
      menu.classList.add("estimate-pop");
      const sizeLabel = this.node("div", "Size", "size-label");
      const size = this.node("div", "", "size-segments"); size.setAttribute("role", "group"); size.setAttribute("aria-label", "Size");
      for (const value of ["XS", "S", "M", "L", "XL"]) {
        const segment = this.button(value, event => { event.stopPropagation(); save("size", value); }, "size-segment");
        segment.setAttribute("aria-label", "Size " + value); size.append(segment);
      }
      const paintSize = () => { for (const segment of size.querySelectorAll("button")) segment.setAttribute("aria-pressed", String(segment.textContent === taskEI(item).size)); };
      paintSize();
      const error = this.node("div", "", "estimate-error"); error.setAttribute("role", "alert");
      const save = async (field, value) => {
        if (menu._piePending) return;
        const previous = item[field]; menu._piePending = true; error.textContent = "";
        for (const input of menu.querySelectorAll("input, select, button")) input.disabled = true;
        try {
          await this.update({id:item.id, [field]:value}); item[field] = value; menu._pieDirty = true;
          paintSize();
          updateLabel();
          const card = anchor.closest("[data-row-id]");
          const pie = card?.querySelector(".pie-glasses"); if (pie) paintGlasses(pie, item);
          if (menu.isConnected && anchor.contains(menu)) closeQaMenus();
        } catch (failure) {
          item[field] = previous; error.textContent = failure.message;
          paintSize();
        } finally {
          menu._piePending = false;
          for (const input of menu.querySelectorAll("input, select, button")) input.disabled = false;
          if (menu._pieClosed) refreshClosedPie(menu);
        }
      };
      menu.append(sizeLabel, size, error);
      requestAnimationFrame(() => {
        if (!menu.isConnected) return;
        const rect = anchor.getBoundingClientRect();
        menu.style.position = "fixed";
        menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - menu.offsetWidth - 8)) + "px";
        menu.style.top = Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - menu.offsetHeight - 8)) + "px";
      });
    });
    return anchor;
  }

  total(item) {
    const children = this.items.filter(i=>i.parent_id===item.id);
    if (!children.length) return {sum:item.effort,partial:item.effort == null && item.extra.kind === "task"};
    const values = children.map(child=>this.total(child));
    const known = values.filter(value=>value.sum != null);
    return {sum:known.length ? known.reduce((sum,v)=>sum+v.sum,0) : null,partial:values.some(value=>value.partial)};
  }

  activity(item) {
    const task = item.extra;
    const block = document.createDocumentFragment();
    const timing = [];
    if (typeof task.active_seconds === "number" && Number.isFinite(task.active_seconds) && task.active_seconds >= 0) {
      const minutes = Math.floor(task.active_seconds / 60);
      const hours = Math.floor(minutes / 60), days = Math.floor(hours / 24);
      timing.push("Worked " + (days ? `${days}d${hours%24}h` : hours ? `${hours}h${minutes%60}m` : `${minutes}m`));
    }
    const created = Date.parse(item.created_est);
    if (Number.isFinite(created)) {
      const minutes = Math.max(0, Math.floor((Date.now() - created) / 60000));
      timing.push(minutes >= 1440 ? `${Math.floor(minutes/1440)}d ago` : minutes >= 60 ? `${Math.floor(minutes/60)}h ago` : `${minutes}m ago`);
    }
    if (timing.length) block.append(this.node("small", timing.join(" · "), "task-timing"));
    const generic = /^(?:working|queued|waiting|waiting for workers|waiting for your answer|reviewing|reviewing child results|continuing|continuing with your answer)[.!…]*$/i;
    const seen = new Set();
    const updates = (Array.isArray(task.updates) ? task.updates : []).filter(entry => entry && typeof entry.text === "string" && entry.text.trim() && !generic.test(entry.text.trim()) && typeof entry.at === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/.test(entry.at) && Number.isFinite(Date.parse(entry.at))).sort((a,b) => Date.parse(b.at) - Date.parse(a.at)).filter(entry => {
      if (!entry || typeof entry.text !== "string" || !entry.text.trim() || generic.test(entry.text.trim()) || typeof entry.at !== "string" || !Number.isFinite(Date.parse(entry.at)) || seen.has(entry.text.trim())) return false;
      seen.add(entry.text.trim()); return true;
    }).slice(0,3);
    if (updates.length) {
      const row = this.node("div", "", "task-update");
      row.title = new Date(updates[0].at).toLocaleString();
      row.append(this.node("span", updates[0].text, "task-update-text"));
      if (updates.length > 1) {
        const expanded = this.activityExpanded.has(item.id);
        const toggle = this.button(expanded ? "⌃" : "⌄", event => { event.stopPropagation(); if (expanded) this.activityExpanded.delete(item.id); else this.activityExpanded.add(item.id); this.view.rerender(); }, "task-update-toggle");
        toggle.setAttribute("aria-label", expanded ? "Hide recent updates" : "Show recent updates"); toggle.setAttribute("aria-expanded", String(expanded)); row.append(toggle);
      }
      block.append(row);
      if (this.activityExpanded.has(item.id)) block.append(this.node("small", new Date(updates[0].at).toLocaleString(), "task-update-history"));
      if (this.activityExpanded.has(item.id)) for (const update of updates.slice(1)) {
        block.append(this.node("small", new Date(update.at).toLocaleString() + " · " + update.text, "task-update-history"));
      }
    }
    return block;
  }

  detail(item) {
    const task = item.extra;
    const box = this.node("div","","task-description");
    const editable = task.interactive && task.status !== "done";
    for (const field of ["summary","notes"]) {
      if (!editable && !item[field] && !this.drafts.has(item.id + ":" + field)) continue;
      box.append(this.description(item,field,editable));
    }
    box.append(this.node("small",task.file + " · " + task.kind + " · " + task.status,"milestone"));
    return box;
  }

  description(item, field, editable) {
    const key = item.id + ":" + field;
    const line = this.view.description(item[field]);
    if (!editable) return line;
    const edit = () => {
      const editor = this.node("div","","sn-editor");
      editor.onclick = event => event.stopPropagation();
      const input = this.node("textarea","","notes-area sn-edit-big");
      const draft = this.drafts.get(key) || {previous:item[field],markdown:item[field]};
      this.drafts.set(key,draft);
      input.value = draft.markdown;
      input.setAttribute("aria-label",field==="summary" ? "Task" : "Requirements");
      input.oninput = () => { draft.markdown=input.value; };
      const actions = this.node("div","","detail-actions");
      const error = this.node("span","","description-error");
      const close = () => {
        this.drafts.delete(key);
        editor.replaceWith(this.description(item,field,editable));
      };
      const cancel = this.button("Cancel",close,"btn btn-sm");
      const save = this.button("Save",async () => {
        save.disabled = cancel.disabled = input.disabled = true;
        try {
          await this.update({id:item.id,field,previous:draft.previous,markdown:input.value});
          item[field] = input.value;
          close();
          await this.refresh();
        } catch (e) {
          error.textContent = e.message;
          save.disabled = cancel.disabled = input.disabled = false;
        }
      },"btn btn-sm btn-accent");
      input.onkeydown = event => {
        if (event.key==="Escape") { event.stopPropagation(); cancel.click(); }
        if ((event.metaKey || event.ctrlKey) && event.key==="Enter") save.click();
      };
      actions.append(save,cancel,error);
      editor.append(input,actions);
      return editor;
    };
    if (this.drafts.has(key)) return edit();
    line.title = "Click to edit";
    line.tabIndex = 0;
    line.onclick = event => {
      if (event.target.closest("a")) return;
      event.stopPropagation();
      const editor = edit();
      line.replaceWith(editor);
      editor.querySelector("textarea").focus();
    };
    line.onkeydown = event => {
      if (event.key==="Enter" && event.target===line) { event.stopPropagation(); line.click(); }
    };
    return line;
  }

  attention() {
    const target = this.get("questions");
    const rows = this.rows.filter(row => row.question);
    const signature = JSON.stringify(rows.map(r => [r.name,r.question,r.answer_pending]));
    if (this.questionSignature === signature) return;
    this.questionSignature = signature;
    target.replaceChildren();
    if (rows.length) target.append(this.node("h2", "Needs attention · " + rows.length));
    for (const row of rows) {
      const q = row.question;
      const card = this.node("article", "", "question");
      card.append(this.node("small",row.name + (q.blocking ? " · Waiting for you" : " · Continuing work")),
                  this.node("h3", q.question));
      if (q.recommendation) card.append(this.node("p","Suggested · " + q.recommendation));
      if (q.sending || row.answer_pending) {
        card.append(this.node("small",q.sending ? "Sending answer · check terminal if delayed" : "Answer queued"));
      } else {
        const options = this.node("form","","options");
        const input = this.node("input");
        input.placeholder = "Your answer";
        input.required = true;
        input.value = this.answers.get(q.token) || "";
        input.oninput = () => this.answers.set(q.token, input.value);
        for (const choice of q.options) options.append(this.button(choice, () => {
          input.value = choice;
          options.requestSubmit();
        }));
        options.append(input,this.node("button","Reply","primary"));
        options.onsubmit = async event => {
          event.preventDefault();
          for (const button of options.querySelectorAll("button")) button.disabled = true;
          try {
            await this.request("act",{action:"answer",name:row.name,token:q.token,answer:input.value});
            this.answers.delete(q.token);
            await this.refresh();
          } catch (e) {
            card.append(this.node("p",e.message));
            for (const button of options.querySelectorAll("button")) button.disabled = false;
          }
        };
        card.append(options);
      }
      target.append(card);
    }
  }

  link(id, label) {
    const a = this.node("a", label + " ↗");
    a.href = this.deck.links[id];
    a.target = "_blank";
    a.rel = "noopener";
    return a;
  }

  field(label, key, type="text", options=[], value="") {
    const wrapper=this.node("label",label);
    const field=this.node(["select","textarea"].includes(type)?type:"input");
    field.name=key;
    if (field.tagName==="INPUT") field.type=type;
    if (type==="select") for (const v of options) field.add(new Option(v || "Unrated",v));
    field.value=value ?? "";
    wrapper.append(field);
    return wrapper;
  }

  latestLaunchable(keys, provider, family) {
    const pattern = provider === "codex" ? /^codex:gpt-([0-9]+(?:\.[0-9]+)*)-([a-z]+)$/
      : /^claude:claude-([a-z]+)(?:-([0-9]+(?:-[0-9]+)*))?$/;
    const candidates = keys.flatMap(key => {
      const match = key.match(pattern);
      if (provider === "claude" && key === "claude:" + family) return [{key, version:[]}];
      if (!match || (provider === "codex" ? match[2] : match[1]) !== family) return [];
      const parts = (provider === "codex" ? match[1] : match[2] || "").split(provider === "codex" ? "." : "-").filter(Boolean);
      if (parts.some(part => part.length >= 8)) return [];
      return [{key, version:parts.map(Number)}];
    });
    candidates.sort((a,b) => {
      for (let i=0; i<Math.max(a.version.length,b.version.length); i++) {
        if (i>=a.version.length) return 1;
        if (i>=b.version.length) return -1;
        if (a.version[i]!==b.version[i]) return b.version[i]-a.version[i];
      }
      return a.key < b.key ? 1 : a.key > b.key ? -1 : 0;
    });
    return candidates[0]?.key;
  }

  async edit(action,task) {
    const fields=this.get("fields");
    this.action=action; this.task=task;
    this.get("formError").textContent="";
    this.get("dialogTitle").textContent=({start:"Start in TermDeck",history:"Memory history"})[action];
    const save=this.get("save");
    save.hidden=action==="history"; save.disabled=true;
    save.textContent=action==="start"?"Start coordinator":"Save";
    fields.replaceChildren();
    this.dialog.showModal();
    try {
      if (action==="history") {
        const data=await this.request("history");
        for (const row of data.sort((a,b)=>b.characters-a.characters)) {
          const details=this.node("details");
          details.append(this.node("summary",row.scope+" · "+row.characters.toLocaleString()+" / "+row.threshold.toLocaleString()+" chars"));
          for (const event of row.history.reverse()) details.append(this.node("p",new Date(event.at*1000).toLocaleString()+" · "+event.operation+" · "+event.before+" → "+event.after));
          if (!row.history.length) details.append(this.node("p","No compaction or digestion recorded."));
          fields.append(details);
        }
        return;
      }
      if (task) fields.append(this.node("p",task.description || task.name,"muted"));
      if (action==="start") {
        const {models}=await this.request("settings?task="+encodeURIComponent(task.name));
        const launchEfforts=["medium","high","xhigh","max"];
        const keys=Object.keys(models).filter(key=>models[key].some(effort=>launchEfforts.includes(effort)));
        if (!keys.length) throw new Error("No allowed model supports medium or higher reasoning effort.");
        const preferred=this.latestLaunchable(keys,"codex","astra") || this.latestLaunchable(keys,"claude","fable") || keys[0];
        fields.append(this.field("Model","model","select",keys,preferred),
                      this.field("Reasoning effort","effort","select"));
        const {model,effort}=this.get("form").elements;
        model.onchange=()=>{
          const eligible=models[model.value].filter(v=>launchEfforts.includes(v));
          effort.replaceChildren(...eligible.map(v=>new Option(v,v,false,v==="medium")));
          save.disabled=!eligible.length;
        };
        model.onchange();
      }
      if (action!=="start") save.disabled=false;
      fields.querySelector("input,select")?.focus();
    } catch(e) { this.get("formError").textContent=e.message; }
  }

  async submit(event) {
    event.preventDefault();
    if (this.get("save").disabled) return;
    const data=Object.fromEntries(new FormData(event.target));
    data.action=this.action;
    data.name=this.task.name;
    this.get("save").disabled=true;
    try {
      await this.request("act",data);
      this.dialog.close();
      await this.refresh();
    } catch(e) { this.get("formError").textContent=e.message; }
    finally { this.get("save").disabled=false; }
  }
}

window.plannerPlugin = new TaskBoard();
