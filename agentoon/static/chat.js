class TaskChat {
  constructor(board) {
    this.board = board;
    this.panels = new Map();
    this.active = null;
    this.timer = setInterval(() => this.refresh(), 5000);
    document.addEventListener?.("selectionchange", () => this.captureSelection());
  }

  key(item) {
    return [location.origin, this.board.registrationName || this.board.projectName || "default", item.id].join("|");
  }

  load(key) {
    try { return JSON.parse(localStorage.getItem("agentoon.chat:" + key) || "{}"); }
    catch (_) { return {}; }
  }

  save(panel) {
    if (!panel.storageKey) return;
    try { localStorage.setItem("agentoon.chat:" + panel.storageKey, JSON.stringify({draft: panel.input.value, binding: panel.pinnedBinding, token: panel.token, unconfirmed: panel.unconfirmed, conversation: panel.conversation.slice(-20)})); }
    catch (_) { /* Storage may be unavailable; retain the in-memory draft. */ }
  }

  element(tag, text, cls) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  }

  create(item) {
    const key = this.key(item);
    const root = this.element("section", "", "task-chat");
    root.setAttribute("aria-label", "Task conversation");
    root.addEventListener("click", event => event.stopPropagation());
    const heading = this.element("div", "", "task-chat-heading");
    const recipient = this.element("strong", "Loading recipient…");
    const status = this.element("span", "", "task-chat-status");
    status.setAttribute("role", "status");
    heading.append(recipient, status);
    const messages = this.element("div", "", "task-chat-messages");
    messages.setAttribute("aria-live", "polite");
    const form = this.element("form");
    const controls = this.element("div", "", "task-chat-controls");
    const current = this.element("span", "Current model and effort unavailable");
    const model = this.element("select"); model.setAttribute("aria-label", "Model");
    const effort = this.element("select"); effort.setAttribute("aria-label", "Reasoning effort");
    controls.append(current, model, effort);
    const input = this.element("textarea");
    input.setAttribute("aria-label", "Message to task coordinator");
    input.placeholder = "Message coordinator…";
    input.disabled = true;
    const send = this.element("button", "Send"); send.type = "submit";
    send.disabled = true;
    const clear = this.element("button", "Clear after checking terminal"); clear.type = "button"; clear.hidden = true;
    const review = this.element("button", "Confirm new recipient"); review.type = "button"; review.hidden = true;
    form.append(controls, input, send, clear, review); root.append(heading, messages, form);
    const panel = {item, key, root, recipient, status, messages, form, current, model, effort, input, send,
                   token: "", unconfirmed: false, clear, review, busy: false, loading: false, version: 0,
                   conversation: [], storageKey: "", pinnedBinding: "", binding: "", ready: false,
                   focus: false, start: 0, end: 0, currentModel: null, currentEffort: null, choices: {},
                   chosenModel: "", chosenEffort: "", selection: null, scopeMismatch: false};
    input.addEventListener("input", () => { this.save(panel); panel.start = input.selectionStart; panel.end = input.selectionEnd; });
    input.addEventListener("focus", () => { panel.focus = true; });
    input.addEventListener("select", () => { panel.start = input.selectionStart; panel.end = input.selectionEnd; });
    input.addEventListener("blur", () => { if (input.isConnected) panel.focus = false; });
    messages.addEventListener("scroll", () => { if (root.isConnected) panel.savedScroll = messages.scrollTop; });
    model.addEventListener("change", () => {
      panel.choiceNotice = "";
      panel.chosenModel = model.value === panel.currentModel ? "" : model.value;
      panel.chosenEffort = "";
      this.efforts(panel); this.updateSend(panel);
    });
    effort.addEventListener("change", () => {
      panel.choiceNotice = "";
      panel.chosenModel ||= panel.currentModel || "";
      panel.chosenEffort = effort.value;
      this.updateSend(panel);
    });
    clear.addEventListener("click", () => this.clear(panel));
    review.addEventListener("click", () => { panel.pinnedBinding = panel.binding; this.save(panel); this.refresh(); });
    form.addEventListener("submit", event => { event.preventDefault(); this.send(panel); });
    return panel;
  }

  toggle(item, trigger) {
    const key = this.key(item);
    if (this.active === key) { const old = this.panels.get(key); if (old) { old.version++; old.selection = null; old.root.remove(); } this.active = null; return; }
    if (this.active) { const old = this.panels.get(this.active); if (old) { old.version++; old.selection = null; old.root.remove(); } }
    let panel = this.panels.get(key);
    if (!panel) { panel = this.create(item); this.panels.set(key, panel); }
    panel.item = item; panel.trigger = trigger; this.active = key;
    panel.messageInitialized = false; panel.reopened = true;
    this.attach(panel); this.refresh();
  }

  attach(panel) {
    const row = document.querySelector(`[data-row-id="${CSS.escape(panel.item.id)}"]`);
    if (!row || row.contains(panel.root)) return;
    row.append(panel.root);
    if (panel.focus) { panel.input.focus({preventScroll: true}); panel.input.setSelectionRange(panel.start, panel.end); }
    this.restoreSelection(panel);
    if (panel.reopened && !panel.selection) panel.messages.scrollTop = panel.messages.scrollHeight;
    else if (typeof panel.savedScroll === "number") panel.messages.scrollTop = panel.savedScroll;
    panel.reopened = false;
  }

  options(select, values, selected) {
    const signature = JSON.stringify([values, selected]);
    if (select.dataset.chatOptions === signature) return;
    select.dataset.chatOptions = signature;
    select.replaceChildren();
    for (const value of values) {
      const option = this.element("option", value || "Choose effort"); option.value = value; select.append(option);
    }
    select.value = values.includes(selected) ? selected : "";
    select.disabled = !values.length;
  }

  efforts(panel) {
    const model = panel.chosenModel || panel.currentModel;
    const values = [...(panel.choices[model] || [])];
    if (!panel.chosenModel && panel.currentEffort && !values.includes(panel.currentEffort)) values.unshift(panel.currentEffort);
    if (panel.chosenModel && !panel.chosenEffort) values.unshift("");
    this.options(panel.effort, values, panel.chosenModel ? panel.chosenEffort : panel.currentEffort);
  }

  updateSend(panel) {
    const incomplete = !!panel.chosenModel && (!panel.chosenEffort || !(panel.choices[panel.chosenModel] || []).includes(panel.chosenEffort));
    panel.send.disabled = !panel.ready || !!panel.token || !panel.review.hidden || incomplete || panel.scopeMismatch;
  }

  selectionActive(panel) {
    const selection = window.getSelection?.();
    return !!selection && !selection.isCollapsed && panel.messages.contains(selection.anchorNode) && panel.messages.contains(selection.focusNode);
  }

  captureSelection() {
    const panel = this.panels.get(this.active);
    if (!panel || panel.scopeMismatch || !panel.root.isConnected) return;
    const selection = window.getSelection?.();
    if (!selection || !this.selectionActive(panel)) {
      panel.selection = null;
      if (panel.deferredMessages) this.renderMessages(panel, panel.deferredMessages);
      return;
    }
    const selected = selection.getRangeAt(0);
    const prefix = selected.cloneRange();
    prefix.selectNodeContents(panel.messages);
    prefix.setEnd(selected.startContainer, selected.startOffset);
    const start = prefix.cloneContents().textContent.length;
    panel.savedScroll = panel.messages.scrollTop;
    panel.selection = {start, end: start + selected.cloneContents().textContent.length, signature: panel.messageSignature};
  }

  restoreSelection(panel) {
    const saved = panel.selection, selection = window.getSelection?.();
    if (!saved || saved.signature !== panel.messageSignature || !selection || !document.createTreeWalker) return;
    if (!selection.isCollapsed && !this.selectionActive(panel)) return;
    const walker = document.createTreeWalker(panel.messages, NodeFilter.SHOW_TEXT);
    let node, offset = 0, startNode = null, endNode = null, startOffset = 0, endOffset = 0;
    while ((node = walker.nextNode())) {
      const end = offset + node.textContent.length;
      if (!startNode && saved.start < end) { startNode = node; startOffset = saved.start - offset; }
      if (saved.end <= end) { endNode = node; endOffset = saved.end - offset; break; }
      offset = end;
    }
    if (!startNode || !endNode) return;
    const range = document.createRange();
    range.setStart(startNode, startOffset); range.setEnd(endNode, endOffset);
    selection.removeAllRanges(); selection.addRange(range);
  }

  renderMessages(panel, messages) {
    const signature = JSON.stringify(messages);
    if (panel.messageSignature === signature) return;
    if (this.selectionActive(panel)) { panel.deferredMessages = messages; return; }
    panel.deferredMessages = null;
    panel.messageSignature = signature;
    const follow = panel.messages.scrollHeight - panel.messages.scrollTop - panel.messages.clientHeight < 60;
    const top = panel.messages.scrollTop;
    panel.messages.replaceChildren();
    for (const message of messages) {
      if (!["user", "assistant"].includes(message.role) || typeof message.text !== "string") continue;
      const row = this.element("div", "", "task-chat-message " + message.role);
      row.append(this.element("strong", message.role === "user" ? "You" : "Agent"), this.element("p", message.text));
      panel.messages.append(row);
    }
    if (!panel.messageInitialized || follow) panel.messages.scrollTop = panel.messages.scrollHeight;
    else panel.messages.scrollTop = top;
    panel.messageInitialized = true;
  }

  overlap(left, right, task) {
    for (let count = Math.min(left.length, right.length); count > 0; count--) {
      const matches = right.slice(0, count).every((row, index) => {
        const existing = left[left.length - count + index];
        return this.sameMessage(existing, row, task);
      });
      if (matches) return count;
    }
    return 0;
  }

  sameMessage(existing, message, task) {
    const prompt = message.role === "user" ? `Task: ${task}\n\n${message.text.trim()}` : message.text;
    return existing.role === message.role && (existing.text === message.text || existing.text === prompt);
  }

  merge(panel, history, replies, ownCoordinator = true) {
    const conversation = [...panel.conversation];
    conversation.push(...replies.slice(this.overlap(conversation, replies, panel.item.id)));
    if (!ownCoordinator) return [...history, ...conversation];
    const remaining = [];
    let historyCursor = 0;
    for (let index = 0; index < conversation.length; index++) {
      const first = conversation[index], second = conversation[index + 1];
      if (first.role === "user" && second?.role === "assistant") {
        let match = -1;
        for (let position = historyCursor; position + 1 < history.length; position++) {
          if (this.sameMessage(history[position], first, panel.item.id) &&
              this.sameMessage(history[position + 1], second, panel.item.id)) {
            match = position; break;
          }
        }
        if (match >= 0) { historyCursor = match + 2; index++; continue; }
        remaining.push(first, second); index++; continue;
      }
      remaining.push(first);
    }
    const tail = history.slice(historyCursor);
    const partial = tail.length && remaining.length &&
      this.sameMessage(tail[tail.length - 1], remaining[0], panel.item.id) ? 1 : 0;
    return [...history, ...remaining.slice(partial)];
  }

  async refresh() {
    const panel = this.panels.get(this.active);
    if (!panel) return;
    this.attach(panel);
    if (panel.busy || panel.loading || panel.scopeMismatch) return;
    panel.loading = true;
    const version = ++panel.version;
    try {
      const data = await this.board.request("chat/read", {name: panel.item.id});
      if (version !== panel.version || this.active !== panel.key) return;
      if (panel.storageKey && panel.storageKey !== data.storage_scope + "|" + panel.item.id) {
        panel.scopeMismatch = true; panel.ready = false; panel.binding = ""; panel.token = "";
        panel.input.value = ""; panel.input.disabled = true; panel.conversation = [];
        panel.selection = null; panel.deferredMessages = null; panel.messageSignature = "";
        panel.messages.replaceChildren(); panel.recipient.textContent = "Project changed";
        panel.current.textContent = ""; panel.model.disabled = true; panel.effort.disabled = true;
        panel.send.disabled = true; panel.clear.hidden = true; panel.review.hidden = true;
        panel.status.textContent = "Project scope changed. Reload to continue.";
        return;
      }
      if (!panel.storageKey && data.storage_scope) {
        panel.storageKey = data.storage_scope + "|" + panel.item.id;
        const saved = this.load(panel.storageKey);
        panel.input.value = typeof saved.draft === "string" ? saved.draft : "";
        panel.pinnedBinding = typeof saved.binding === "string" ? saved.binding : "";
        panel.conversation = Array.isArray(saved.conversation) ? saved.conversation.slice(-20) : [];
        panel.input.disabled = false;
      }
      const binding = data.binding || "";
      if (panel.binding && binding !== panel.binding && panel.chosenModel) {
        panel.chosenModel = ""; panel.chosenEffort = "";
        panel.choiceNotice = "Recipient changed; model choice reset.";
      }
      panel.binding = binding;
      panel.input.readOnly = !data.recipient;
      if (!panel.pinnedBinding || !panel.input.value.trim()) panel.pinnedBinding = panel.binding;
      panel.ready = !!data.online && !!panel.binding && !!panel.storageKey;
      panel.review.hidden = !panel.input.value.trim() || !panel.pinnedBinding || !panel.binding || panel.pinnedBinding === panel.binding;
      if (data.pending) {
        panel.token = data.pending.token;
        panel.unconfirmed = ["unconfirmed", "replaced"].includes(data.pending.state);
      } else { panel.token = ""; panel.unconfirmed = false; }
      panel.clear.hidden = !panel.token || data.pending?.state === "sending";
      panel.send.disabled = !panel.ready || !!panel.token || !panel.review.hidden;
      if (panel.token && data.pending.state === "pending" && (data.online || data.status === "busy")) {
        const reply = await this.board.request("chat/poll", {name: panel.item.id, token: panel.token});
        if (version !== panel.version || this.active !== panel.key) return;
        if (!reply.pending) {
          panel.token = "";
          panel.clear.hidden = true;
          panel.conversation.push(...(reply.messages || []));
          this.save(panel);
        }
      }
      panel.recipient.textContent = "To: " + (data.recipient || "No coordinator");
      panel.status.textContent = panel.unconfirmed ? "Delivery unconfirmed or replaced · inspect terminal" : panel.token ? "Waiting for reply" : data.status === "busy" || data.status === "waiting" ? "Busy or waiting" : data.online ? "Online" : "Offline · start or resume explicitly";
      this.renderMessages(panel, this.merge(panel, data.messages || [], data.task_reply || [], data.recipient === panel.item.id));
      panel.currentModel = data.model; panel.currentEffort = data.effort; panel.choices = data.choices || {};
      if (panel.chosenModel && (!panel.choices[panel.chosenModel] ||
          (panel.chosenEffort && !panel.choices[panel.chosenModel].includes(panel.chosenEffort)))) {
        panel.chosenModel = ""; panel.chosenEffort = "";
        panel.choiceNotice = "Model choice unavailable; reset to current.";
      }
      if (panel.choiceNotice && !panel.token) panel.status.textContent = panel.choiceNotice;
      panel.current.textContent = "Current: " + (data.model || "model unavailable") + " / " + (data.effort || "effort unavailable");
      const models = Object.keys(panel.choices);
      if (data.model && !models.includes(data.model)) models.unshift(data.model);
      this.options(panel.model, models, panel.chosenModel || data.model);
      this.efforts(panel);
      panel.model.title = data.model || "Current model unavailable";
      panel.effort.title = data.effort || "Current effort unavailable";
      this.updateSend(panel);
    } catch (error) {
      if (version === panel.version && this.active === panel.key) { panel.status.textContent = error.message; panel.send.disabled = true; }
    } finally { panel.loading = false; }
  }

  async send(panel) {
    if (panel.busy || panel.token || panel.scopeMismatch || panel.send.disabled || !panel.ready || !panel.binding || panel.binding !== panel.pinnedBinding || !panel.input.value.trim()) return;
    panel.busy = true; panel.send.disabled = true; ++panel.version;
    const text = panel.input.value;
    const changed = !!panel.chosenModel && !!panel.chosenEffort &&
      (panel.chosenModel !== panel.currentModel || panel.chosenEffort !== panel.currentEffort);
    try {
      const result = await this.board.request("chat/send", {name: panel.item.id, text,
        model: changed ? panel.chosenModel : "", effort: changed ? panel.chosenEffort : "", binding: panel.pinnedBinding});
      panel.token = result.token;
      panel.unconfirmed = result.unconfirmed === "true";
      panel.chosenModel = ""; panel.chosenEffort = ""; panel.choiceNotice = "";
      if (!panel.unconfirmed) panel.conversation.push({role:"user", text});
      if (!panel.unconfirmed && panel.input.value === text) panel.input.value = "";
      this.save(panel); panel.status.textContent = panel.unconfirmed ? "Delivery unconfirmed · check terminal" : "Waiting for reply";
    } catch (error) { panel.status.textContent = error.message + " · check terminal before retrying"; }
    finally { panel.busy = false; if (this.active === panel.key) this.refresh(); }
  }

  async clear(panel) {
    if (panel.busy || !panel.token || !window.confirm("Have you checked the terminal? Clearing does not undo a sent message.")) return;
    panel.busy = true;
    try {
      await this.board.request("chat/clear", {name: panel.item.id, token: panel.token});
      panel.token = ""; panel.unconfirmed = false; this.save(panel);
    } catch (error) { panel.status.textContent = error.message; }
    finally { panel.busy = false; this.refresh(); }
  }
}
window.TaskChat = TaskChat;
