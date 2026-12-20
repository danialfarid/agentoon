(() => {
  "use strict";

  class TicketDom {
    static sizes = ["XS", "S", "M", "L", "XL"];
    static levels = [1, 2, 3, 4, 5];
    static dateFormat = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", timeZone: "UTC"});
    static markdownTags = new Set("a blockquote br code del em h1 h2 h3 h4 h5 h6 hr li ol p pre s strong table tbody td th thead tr ul".split(" "));

    static node(tag, text = "", className = "") {
      const node = document.createElement(tag);
      node.className = className;
      node.textContent = text;
      return node;
    }

    static button(text, handler, className = "") {
      const node = this.node("button", text, className);
      node.type = "button";
      node.addEventListener("click", handler);
      return node;
    }

    static isolate(node) {
      for (const name of ["click", "dblclick", "pointerdown", "mousedown", "keydown"]) {
        node.addEventListener(name, event => event.stopPropagation());
      }
      return node;
    }

    static error() {
      const node = this.node("div", "", "at-ticket-error");
      node.setAttribute("role", "alert");
      return node;
    }

    static label(text, input) {
      const label = this.node("label");
      label.append(this.node("span", text), input);
      input.setAttribute("aria-label", text);
      return label;
    }

    static sizeLevel(item) {
      const sized = this.sizes.indexOf(item.size);
      if (sized !== -1) return sized + 1;
      if (item.effort == null) return 3;
      const bucket = [1, 2, 3, 5].findIndex(limit => item.effort <= limit);
      return bucket === -1 ? 5 : bucket + 1;
    }

    static glyph(kind, ...paths) {
      const slot = this.node("span", "", "at-ticket-glyph at-ticket-" + kind);
      slot.setAttribute("aria-hidden", "true");
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 20 20");
      svg.setAttribute("focusable", "false");
      for (const [shape, weight, part] of paths) {
        const path = document.createElementNS(svg.namespaceURI, "path");
        path.setAttribute("d", shape);
        path.setAttribute("stroke-width", String(weight));
        if (part) path.setAttribute("class", "at-ticket-gauge-" + part);
        svg.append(path);
      }
      slot.append(svg);
      return slot;
    }

    static priority(level) {
      const halfWidth = 2.25 + level * 0.7;
      const halfHeight = 3 + level;
      const tip = 10 - halfHeight;
      const wings = tip + halfWidth;
      const shape = `M10 ${10 + halfHeight} V${tip} M${10 - halfWidth} ${wings} L10 ${tip} ${10 + halfWidth} ${wings}`;
      return this.glyph("priority", [shape, 0.9 + 0.32 * level]);
    }

    static shirt(level) {
      const halfSleeves = 3 + level;
      const halfHeight = 2.8 + 0.88 * level;
      const top = 10 - halfHeight;
      const shoulder = halfSleeves * 0.44;
      const sleeveTop = top + halfHeight * 0.46;
      const sleeveEnd = top + halfHeight * 1.06;
      const underarm = top + halfHeight * 0.93;
      const hem = 10 + halfHeight;
      const shape = `M${10 - shoulder} ${top} L${10 - halfSleeves} ${sleeveTop} ${10 - halfSleeves * 0.78} ${sleeveEnd}
        ${10 - shoulder} ${underarm} V${hem} H${10 + shoulder} V${underarm}
        L${10 + halfSleeves * 0.78} ${sleeveEnd} ${10 + halfSleeves} ${sleeveTop} ${10 + shoulder} ${top}
        Q10 ${top + halfHeight * 0.73} ${10 - shoulder} ${top} Z`;
      return this.glyph("shirt", [shape, 0.9 + 0.3 * level]);
    }

    static gauge(ratio) {
      const minRatio = 1 / this.sizes.length;
      const maxRatio = this.levels.at(-1);
      const progress = Math.log(ratio / minRatio) / Math.log(maxRatio / minRatio);
      const angle = Math.PI * (1 - progress);
      const radius = 5.5;
      const x = 10 + radius * Math.cos(angle);
      const y = 14 - radius * Math.sin(angle);
      return this.glyph("ei", ["M2.5 14 A7.5 7.5 0 0 1 17.5 14", 1.7, "track"],
                        [`M10 14 L${x} ${y}`, 2, "needle"]);
    }

    static date(value) {
      const parsed = new Date(value + "T00:00:00Z");
      const date = this.node("time", Number.isNaN(parsed.valueOf()) ? value : this.dateFormat.format(parsed), "at-ticket-date");
      date.dateTime = value;
      date.title = "End date: " + value;
      return date;
    }

    static duration(seconds, exact = false) {
      const total = Math.floor(seconds);
      const periods = [["d", 86400], ["h", 3600], ["m", 60], ["s", 1]];
      const parts = periods.flatMap(([unit, step], index) => {
        const count = Math.floor((index ? total % periods[index - 1][1] : total) / step);
        return count ? [count + unit] : [];
      });
      return (exact ? parts.join(" ") : parts[0]) || "0s";
    }

    static requirements(content, notes) {
      if (!notes) return;
      if (!/^\s*#{1,6}\s+requirements\s*$/im.test(notes)) content.append(this.node("h3", "Requirements"));
      content.append(this.markdown(notes));
    }

    static markdown(text, literalHtml = false) {
      const panel = this.node("div", "", "at-ticket-markdown");
      if (!window.marked?.parse) {
        panel.classList.add("at-ticket-plain");
        panel.textContent = text;
        return panel;
      }
      const inert = document.createElement("template");
      inert.innerHTML = (literalHtml ? this.literalParser() : window.marked).parse(text, {async: false, gfm: true});
      this.copyMarkdown(inert.content, panel);
      return panel;
    }

    // Agent-written text: markdown is rendered, raw HTML in it is shown as the text it is.
    static literalParser() {
      if (!this.literal) {
        const escape = value => String(value).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})[c]);
        this.literal = typeof window.marked.Marked === "function"
          ? new window.marked.Marked({renderer: {html: token => escape(typeof token === "string" ? token : token.text)}})
          : window.marked;
      }
      return this.literal;
    }

    static copyMarkdown(source, target) {
      for (const child of source.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) {
          target.append(document.createTextNode(child.nodeValue));
        } else if (child.namespaceURI === "http://www.w3.org/1999/xhtml" && this.markdownTags.has(child.localName)) {
          const safe = this.node(child.localName);
          if (child.localName === "a") {
            const href = child.getAttribute("href")?.trim();
            if (href && /^(https?:\/\/|mailto:)/i.test(href)) {
              safe.href = href;
              safe.target = "_blank";
              safe.rel = "noopener noreferrer";
            }
          }
          this.copyMarkdown(child, safe);
          target.append(safe);
        } else if (child.localName === "img") {
          target.append(document.createTextNode(child.getAttribute("alt") || ""));
        }
      }
    }
  }

  // One safe markdown renderer for questions and the Conversation view too.
  window.ATMarkdown = text => TicketDom.markdown(String(text ?? ""), true);

  class TicketHierarchy {
    constructor(items) {
      this.items = items;
      this.rows = new Map(items.map(item => [item.id, {item, children: 0, done: 0, total: 0}]));
      for (const item of items) {
        const parent = this.rows.get(item.parent_id);
        if (parent) parent.children++;
      }
      const pending = [...this.rows.values()].filter(row => !row.children);
      while (pending.length) {
        const row = pending.pop();
        const parent = this.rows.get(row.item.parent_id);
        if (!parent) continue;
        parent.total += row.total + 1;
        parent.done += row.done + Number(row.item.status === "done");
        if (--parent.children === 0) pending.push(parent);
      }
    }

    counts(item) {
      const row = this.rows.get(item.id);
      if (!row || row.children || !row.total) return null;
      const {done_count: done, total_count: total} = item.extra ?? {};
      return done === row.done && total === row.total ? {done, total} : {done: row.done, total: row.total};
    }
  }

  class DoneConfirmation {
    static targetKey(target) { return JSON.stringify([target.title, target.role, target.host, target.task]); }

    // plans: the requests picked; children: open child requests Mark done takes along (each with its own plan).
    constructor(plans, children = []) {
      const single = plans.length === 1;
      this.dialog = TicketDom.node("dialog", "", "at-done-dialog at-dialog");
      this.dialog.setAttribute("aria-labelledby", "at-done-title");
      const heading = TicketDom.node("h2", single ? "Mark done: " + plans[0].title : "Mark " + plans.length + " requests done?");
      heading.id = "at-done-title";
      this.dialog.append(heading);
      if (single) this.dialog.append(TicketDom.node("p", plans[0].id, "at-done-task"));
      else {
        const list = TicketDom.node("ul", "", "at-done-targets");
        for (const plan of plans) list.append(TicketDom.node("li", plan.title));
        this.dialog.append(list);
      }
      if (children.length) {
        this.dialog.append(TicketDom.node("p", "Includes " + children.length + " open child " +
          (children.length === 1 ? "request" : "requests") + ", marked done first:"));
        const list = TicketDom.node("ul", "", "at-done-targets at-done-children");
        for (const child of children) list.append(TicketDom.node("li", child.title));
        this.dialog.append(list);
      }
      const seen = new Set();
      const targets = [...plans, ...children].flatMap(plan => plan.targets).filter(target => {
        const key = DoneConfirmation.targetKey(target);
        return !seen.has(key) && seen.add(key);
      });
      this.targets = seen;
      if (targets.length) {
        this.dialog.append(TicketDom.node("p", "These running agents will be stopped. Work in progress may be interrupted."));
        const list = TicketDom.node("ul", "", "at-done-targets");
        for (const target of targets) {
          list.append(TicketDom.node("li", target.title + " · " + target.role + " · " + target.host + " (" + target.task + ")"));
        }
        this.dialog.append(list);
      } else {
        this.dialog.append(TicketDom.node("p", "No running agents will be stopped."));
      }
      const others = children.length ? "Other requests, transcripts and results stay unchanged."
        : single ? "Only this request will be marked done. Other requests, transcripts and results stay unchanged."
        : "Only the selected requests will be marked done.";
      this.dialog.append(TicketDom.node("p", others + (single ? "" : " The same note applies to each.")));
      this.note = TicketDom.node("textarea");
      this.note.rows = 3;
      this.note.maxLength = 2000;
      const cancel = TicketDom.button("Cancel", () => this.dialog.close());
      const confirm = TicketDom.button("Mark done", () => this.dialog.close("confirmed"), "at-done-confirm");
      // Enter confirms when nothing is stopped; with running agents the safe default stays Cancel.
      this.initial = targets.length ? cancel : confirm;
      const actions = TicketDom.node("div", "", "at-ticket-actions");
      actions.append(cancel, confirm);
      this.dialog.append(TicketDom.label("Completion note (optional)", this.note), actions);
    }

    open() {
      return new Promise(resolve => {
        this.dialog.addEventListener("close", () => {
          resolve(this.dialog.returnValue === "confirmed" ? this.note.value : null);
          this.dialog.remove();
        }, {once: true});
        document.body.append(this.dialog);
        this.dialog.showModal();
        this.initial.focus();
      });
    }

    close() {
      if (this.dialog.open) this.dialog.close();
    }
  }

  class TicketLifecycleActions {
    constructor(controls) {
      this.controls = controls;
      this.pending = new Set();
      this.notice = null;
      this.confirmation = null;
    }

    show(scope, message) {
      if (!this.controls.sameProject(scope)) return;
      this.notice = message ? scope : null;
      this.controls.report(message);
    }

    sync() {
      if (this.notice && !this.controls.sameProject(this.notice)) {
        this.notice = null;
        this.controls.report("");
      }
      if (this.confirmation && !this.confirmation.items.every(item => this.sameTicket(this.confirmation.scope, item))) {
        this.confirmation.dialog.close();
      }
    }

    allowed(scope, item) {
      return !!scope.project && !!item && !scope.at.app?.readOnlyMode && this.controls.sameProject(scope);
    }

    sameTicket(scope, item) {
      const latest = scope.at.item?.(item.id);
      return this.allowed(scope, latest) && latest.status !== "done" && latest.title === item.title;
    }

    preview(scope, id) {
      return scope.at.api("tickets/done-preview", {method: "POST", body: {id}});
    }

    static validPlan(plan, id) {
      return plan?.id === id && Array.isArray(plan.targets) && typeof plan.confirmation === "string";
    }

    depth(scope, id) {
      let depth = 0;
      for (let item = scope.at.item(id), seen = new Set(); item?.parent_id && !seen.has(item.id); item = scope.at.item(item.parent_id)) {
        seen.add(item.id);
        depth++;
      }
      return depth;
    }

    async markDone(selection) {
      const scope = this.controls.scope();
      const ids = Array.isArray(selection) ? [...new Set(selection)] : [selection];
      const items = ids.map(id => scope.at?.item?.(id));
      if (!items.length || items.some(item => !this.allowed(scope, item) || item.status === "done")) {
        this.show(scope, scope.at?.app?.readOnlyMode ? "This desktop is read-only." : "Choose an open request.");
        return false;
      }
      const keys = ids.map(id => JSON.stringify([scope.project, id]));
      if (keys.some(key => this.pending.has(key)) || this.confirmation) return false;
      for (const key of keys) this.pending.add(key);
      let sent = false;
      let marked = [];
      try {
        this.show(scope, "");
        const plans = await Promise.all(ids.map(id => this.preview(scope, id)));
        if (plans.some((plan, i) => !this.sameTicket(scope, items[i]) || !TicketLifecycleActions.validPlan(plan, ids[i]) ||
          plan.title !== items[i].title)) {
          this.show(scope, "The request changed. Refresh and preview it again.");
          return false;
        }
        // A parent takes its open children along: the server names them, the page keeps those it shows as open.
        const childIds = [...new Set(plans.flatMap(plan => Array.isArray(plan.children) ? plan.children.map(child => child.id) : []))]
          .filter(id => !ids.includes(id) && scope.at.item(id) && scope.at.item(id).status !== "done");
        const childItems = childIds.map(id => scope.at.item(id));
        const childPlans = await Promise.all(childIds.map(id => this.preview(scope, id)));
        if (childPlans.some((plan, i) => !TicketLifecycleActions.validPlan(plan, childIds[i]))) {
          this.show(scope, "A child request changed. Refresh and preview it again.");
          return false;
        }
        if (this.confirmation) return false;
        this.controls.description.dismiss();
        const dialog = new DoneConfirmation(plans, childPlans);
        this.confirmation = {scope, items, dialog};
        const note = await dialog.open();
        this.confirmation = null;
        if (note === null || !items.every(item => this.sameTicket(scope, item))) return false;
        sent = true;
        // Children deepest first, then the picked requests; rows show as done at once.
        const order = [...childPlans.map((plan, i) => ({plan, item: childItems[i]})), ...plans.map((plan, i) => ({plan, item: items[i]}))]
          .map(entry => ({...entry, depth: this.depth(scope, entry.plan.id)}));
        marked = order.map(entry => entry.plan.id);
        scope.at.markPendingDone?.(marked, note);
        const levels = [...new Set(order.map(entry => entry.depth))].sort((a, b) => b - a);
        const total = order.length;
        let finished = 0;
        const failures = [];
        const finish = async ({plan, item}) => {
          let confirmation = plan.confirmation;
          for (let attempt = 0; ; attempt++) {
            try {
              const result = await scope.at.api("tickets/done", {method: "POST", body: {id: plan.id, confirmation, completion_note: note}});
              if (result?.ok !== true) throw new Error("Done was not confirmed.");
              return;
            } catch (error) {
              // Closing a child changes its parent's plan. Go on only if it would stop nothing new.
              if (attempt || !/\(409\)/.test(error.message || "")) throw error;
              const again = await this.preview(scope, plan.id);
              if (!TicketLifecycleActions.validPlan(again, plan.id) ||
                  again.targets.some(target => !dialog.targets.has(DoneConfirmation.targetKey(target)))) throw error;
              confirmation = again.confirmation;
            }
          }
        };
        for (const depth of levels) {
          const level = order.filter(entry => entry.depth === depth);
          const results = await Promise.allSettled(level.map(entry => finish(entry).finally(() => {
            finished++;
            if (total > 1 && this.controls.sameProject(scope)) this.show(scope, `Marking done ${finished}/${total}…`);
          })));
          if (!this.controls.sameProject(scope)) return false;
          const uncertain = [];
          results.forEach((result, i) => {
            if (result.status !== "rejected") return;
            if (result.reason.unconfirmed) uncertain.push(level[i].plan);
            else failures.push(level[i].item.title + " — " + result.reason.message);
          });
          if (uncertain.length) {
            this.show(scope, "Checking saved request statuses…");
            const {items} = await scope.at.api("tickets");
            const missing = uncertain.filter(plan => !items.some(item =>
              item.id === plan.id && item.status === "done" && !item.extra?.is_live &&
              (!note.trim() || item.extra?.completion_note === note.trim())));
            if (missing.length) failures.push("Could not confirm Done for " + missing.map(plan => plan.title).join(", ") + ".");
          }
          if (failures.length) break;
        }
        if (!this.controls.sameProject(scope)) return false;
        this.show(scope, "");
        scope.at.settleDone?.(marked);
        marked = [];
        if (!scope.at.settleDone) await this.refresh(scope, order.map(entry => entry.plan.id));
        if (failures.length) throw new Error(failures.join("\n"));
        return true;
      } catch (error) {
        if (marked.length && this.controls.sameProject(scope)) scope.at.settleDone?.(marked);
        const message = error.message || "Could not mark this request done.";
        this.show(scope, sent ? message + " Check the request and its agents before trying again." : message);
        return false;
      } finally {
        for (const key of keys) this.pending.delete(key);
      }
    }

    async refresh(scope, ids) {
      const stale = () => this.controls.sameProject(scope) && ids.some(id => scope.at.item?.(id)?.status !== "done");
      try {
        await scope.at.refresh?.();
        if (stale()) await scope.at.refresh?.();
        if (stale()) this.show(scope, "Saved. Refresh to see Done.");
      } catch {
        this.show(scope, "Saved, but the requests could not be refreshed.");
      }
    }
  }

  class TicketControls {
    static estimateFields = ["priority_level", "impact", "size", "eta_date"];

    constructor() {
      this.creates = new Map();
      this.editor = null;
      this.pendingEstimates = new Set();
      this.lifecycle = new TicketLifecycleActions(this);
      this.description = new TicketDescription(this);
      this.statusError = null;
      this.hierarchy = null;
    }

    scope() {
      const at = window.AT;
      return {at, project: at?.project, selected: at?.selected};
    }

    sameProject(scope) {
      const nativeProject = scope.at?.app?.projectSlug;
      return window.AT === scope.at && scope.at?.project === scope.project
        && (nativeProject == null || nativeProject === scope.project);
    }

    current(scope) {
      return this.sameProject(scope) && scope.at?.selected === scope.selected;
    }

    async write(scope, method, body) {
      if (!scope.project || !scope.at?.api || !this.current(scope)) {
        throw new Error("Selection changed. Reopen the editor to save this draft.");
      }
      const result = await scope.at.api("tickets", {method, body});
      this.refreshAfterWrite(scope, method, body).catch(() => {
        if (this.sameProject(scope)) this.report("Saved, but the requests could not be refreshed.");
      });
      return result;
    }

    async refreshAfterWrite(scope, method, body) {
      if (!this.sameProject(scope) || !scope.at.refresh) return;
      await scope.at.refresh();
      if (method !== "PATCH" || !this.sameProject(scope)) return;
      const item = scope.at.item?.(body.id);
      if (TicketControls.estimateFields.some(key => Object.hasOwn(body, key)
        && (!item || (item[key] ?? null) !== body[key]))) await scope.at.refresh();
    }

    report(message) {
      const bar = document.getElementById("bottombar");
      if (!bar) return;
      if (!message) {
        this.notice?.remove();
        this.statusError = null;
        return;
      }
      if (!this.statusError?.isConnected) {
        this.notice = TicketDom.node("div", "", "at-ticket-notice");
        this.statusError = TicketDom.error();
        const dismiss = TicketDom.button("×", () => this.report(""));
        dismiss.setAttribute("aria-label", "Dismiss notification");
        this.notice.append(this.statusError, dismiss);
        bar.append(this.notice);
      }
      this.statusError.textContent = message;
    }

    preview(item) {
      const preview = TicketDom.node("article", "", "at-task-preview");
      preview.append(TicketDom.node("h1", item.title));
      const content = TicketDom.node("div", "", "at-preview-copy");
      content.append(TicketDom.markdown(item.summary || ""));
      TicketDom.requirements(content, item.notes);
      preview.append(content);
      return preview;
    }

    metadata(item) {
      const timing = this.timing(item);
      const root = TicketDom.isolate(TicketDom.node("span", "", "at-ticket-metadata"));
      const items = window.AT?.items;
      if (items && this.hierarchy?.items !== items) this.hierarchy = new TicketHierarchy(items);
      const counts = items ? this.hierarchy.counts(item) : null;
      root.append(this.planning(item, timing, counts));
      if (counts) {
        const counter = TicketDom.node("span", counts.done + "/" + counts.total, "at-ticket-count");
        counter.title = this.completionLabel(counts);
        counter.setAttribute("aria-hidden", "true");
        root.append(counter);
      }
      if (item.eta_date) root.append(TicketDom.date(item.eta_date));
      if (timing) root.append(timing);
      return root;
    }

    timing(item) {
      const seconds = item.extra?.active_seconds;
      const created = Date.parse(item.created_est);
      const elapsed = Number.isFinite(created) ? Math.max(0, (Date.now() - created) / 1000) : null;
      const active = Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
      if (active === null && elapsed === null) return null;
      const timing = TicketDom.node("span", [active, elapsed].filter(value => value !== null)
        .map(value => TicketDom.duration(value)).join("/"), "at-ticket-time");
      timing.title = [
        active !== null ? "Active: " + TicketDom.duration(active, true) : "",
        elapsed !== null ? "Elapsed: " + TicketDom.duration(elapsed, true) + " · Created: " + item.created_est : "",
      ].filter(Boolean).join("\n");
      return timing;
    }

    completionLabel({done, total}) {
      return done + " of " + total + (total === 1 ? " subtask complete" : " subtasks complete");
    }

    planning(item, timing, counts) {
      const priority = item.priority_level ?? 3;
      const impact = item.impact ?? 3;
      const level = TicketDom.sizeLevel(item);
      const size = TicketDom.sizes[level - 1];
      const ratio = impact / level;
      const button = TicketDom.isolate(TicketDom.button("", event => this.edit(item.id, event.currentTarget), "at-ticket-estimates"));
      button.dataset.atTicketEdit = item.id;
      button.dataset.atTicketProject = window.AT?.project || "";
      button.setAttribute("aria-haspopup", "dialog");
      const values = [
        "Priority: " + priority, "Impact: " + impact,
        "Effort level: " + level + " (" + size + (item.size == null && item.effort != null ? ", " + item.effort + " legacy points" : "") + ")",
        `EI: ${ratio} (${impact} ÷ ${level})`,
        item.eta_date ? "End date: " + item.eta_date : "", counts ? this.completionLabel(counts) : "",
      ].filter(Boolean);
      button.setAttribute("aria-label", ["Edit estimates for " + item.title, ...values].join("; "));
      button.title = [...values, timing?.title].filter(Boolean).join("\n");
      button.append(TicketDom.priority(priority), TicketDom.gauge(ratio), TicketDom.shirt(level));
      return button;
    }

    reconcileFocused() {
      const button = document.activeElement;
      const metadata = button?.parentElement;
      const scope = this.scope();
      if (!button?.dataset.atTicketEdit || !metadata?.classList.contains("at-ticket-metadata")
        || button.dataset.atTicketProject !== scope.project || !this.sameProject(scope)) return;
      const item = scope.at.item?.(button.dataset.atTicketEdit);
      if (!item) return;
      const fresh = this.metadata(item);
      if (metadata.isEqualNode(fresh)) return;
      const [estimates, ...details] = fresh.children;
      button.title = estimates.title;
      button.setAttribute("aria-label", estimates.getAttribute("aria-label"));
      if (![...button.children].every((child, index) => child.isEqualNode(estimates.children[index]))) {
        button.replaceChildren(...estimates.children);
      }
      while (button.nextSibling) button.nextSibling.remove();
      metadata.append(...details);
    }

    create(parentId, domain, container, status = "backlog") {
      const scope = this.scope();
      const parent = parentId ?? null;
      const owner = domain ?? ".";
      if (!container || !scope.project) return null;
      const key = JSON.stringify([scope.project, parent, owner, status]);
      const draft = this.creates.get(key) || {title: "", goal: "", error: "", busy: false};
      this.creates.set(key, draft);
      const existing = [...container.querySelectorAll(".at-ticket-create")].find(node => node.dataset.key === key);
      if (existing) return existing;
      const form = TicketDom.isolate(TicketDom.node("form", "", "at-ticket-form at-ticket-create"));
      form.dataset.key = key;
      const title = TicketDom.node("input");
      title.type = "text";
      title.required = true;
      title.maxLength = 120;
      title.placeholder = "Request title";
      title.value = draft.title;
      const goal = TicketDom.node("textarea");
      goal.rows = 4;
      goal.placeholder = "Optional · Markdown · the title is used when empty";
      goal.value = draft.goal;
      // With the sessions surface, the form carries the prompt footer's provider / model / effort / permission.
      const launchHost = TicketDom.node("div", "", "at-ticket-launch");
      const launch = scope.at?.sessions?.launchControls?.(launchHost) || null;
      const permission = TicketDom.node("select", "", "at-ticket-select");
      permission.append(new Option("Workspace edits", "workspace-write"), new Option("Read only", "read-only"),
        new Option("Full access (YOLO)", "full-access"));
      permission.value = draft.permission || "workspace-write";
      permission.onchange = () => { draft.permission = permission.value; };
      title.addEventListener("input", () => { draft.title = title.value; });
      goal.addEventListener("input", () => { draft.goal = goal.value; });
      const error = TicketDom.error();
      error.textContent = draft.error;
      const cancel = TicketDom.button("Cancel", () => {
        if (draft.busy) return;
        this.creates.delete(key);
        form.remove();
      });
      const submit = TicketDom.node("button", "Create", launch ? "" : "at-ticket-primary");
      submit.title = "Create without starting; start it later from its prompt";
      const start = TicketDom.node("button", "Create & start", "at-ticket-primary");
      start.type = "submit";
      start.hidden = !launch;
      const actions = TicketDom.node("div", "", "at-ticket-actions");
      actions.append(cancel, submit, start);
      // Where the request goes: the sidebar's domain, or the parent it is created under.
      const place = TicketDom.node("div", "", "at-ticket-place");
      const parentItem = parent ? scope.at?.item?.(parent) : null;
      place.append(TicketDom.node("span", "In", "at-ticket-place-label"),
        TicketDom.node("span", owner === "." ? "All domains (project root)" : owner, "at-ticket-chip"));
      if (parentItem) place.append(TicketDom.node("span", "under", "at-ticket-place-label"),
        TicketDom.node("span", parentItem.title, "at-ticket-chip at-ticket-chip-parent"));
      const mac = /Mac|iPhone|iPad/.test(navigator.platform);
      const hint = TicketDom.node("span", launch
        ? `${mac ? "⌘↵" : "Ctrl+Enter"} create & start · ${mac ? "⌥↵" : "Alt+Enter"} create in Backlog · Esc cancel`
        : `${mac ? "⌘↵" : "Ctrl+Enter"} create · Esc cancel`, "at-ticket-hint");
      actions.prepend(hint);
      if (launch) launchHost.prepend(TicketDom.node("span", "Agent", "at-ticket-place-label"));
      form.append(place, TicketDom.label("Title", title), TicketDom.label("Description", goal),
        launch ? launchHost : TicketDom.label("Permission", permission), error, actions);
      let mode = "create";
      form.addEventListener("keydown", event => {
        if (event.isComposing) return;
        if (event.key === "Escape" && !event.metaKey && !event.ctrlKey && !event.altKey) {
          event.preventDefault();
          cancel.click();
        } else if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
          event.preventDefault();
          form.requestSubmit(launch ? start : submit);
        } else if (launch && event.key === "Enter" && event.altKey && !event.metaKey && !event.ctrlKey) {
          event.preventDefault();
          mode = "backlog";
          form.requestSubmit(submit);
        }
      });
      submit.addEventListener("click", () => { if (mode !== "backlog") mode = "create"; });
      start.addEventListener("click", () => { mode = "start"; });
      form.addEventListener("submit", async event => {
        event.preventDefault();
        const action = event.submitter === start ? "start" : mode === "backlog" ? "backlog" : "create";
        mode = "create";
        if (draft.busy) return;
        if (!this.sameProject(scope)) {
          draft.error = error.textContent = "Selection changed. Reopen the editor to save this draft.";
          return;
        }
        const submitScope = this.scope();
        draft.title = title.value;
        draft.goal = goal.value;
        let choice = null;
        if (action === "start") {
          try { choice = launch.choice(); } catch (failure) {
            draft.error = error.textContent = failure.message;
            return;
          }
        }
        draft.busy = submit.disabled = start.disabled = cancel.disabled = true;
        title.readOnly = goal.readOnly = true;
        draft.error = error.textContent = "";
        try {
          const goalText = draft.goal.trim() ? draft.goal : draft.title.trim();
          const requested = launch ? TicketControls.requestPermission(launch.permission.value) : permission.value;
          const created = await this.write(submitScope, "POST", {description: draft.title.trim(), goal: goalText, parent, owner,
            status: action === "backlog" ? "backlog" : action === "start" ? "active" : status, permission: requested});
          this.creates.delete(key);
          if (this.sameProject(scope)) {
            form.remove();
            if (typeof created?.id === "string") {
              void this.openCreated(submitScope, created.id, action === "start" ? {choice, text: goalText} : null);
            }
          }
        } catch (failure) {
          draft.error = failure.message || "Could not create the request.";
          if (this.current(submitScope)) error.textContent = draft.error;
        } finally {
          draft.busy = submit.disabled = start.disabled = cancel.disabled = false;
          title.readOnly = goal.readOnly = false;
        }
      });
      container.append(form);
      title.focus();
      return form;
    }

    // The request-level boundary that matches the agent permission picked in the form.
    static requestPermission(value) {
      return {"read-only": "read-only", plan: "read-only", "full-access": "full-access"}[value] || "workspace-write";
    }

    // A new request opens at once, with its prompt ready for the first message, or started with it.
    async openCreated(scope, id, start = null) {
      const at = scope.at;
      for (let attempt = 0; attempt < 3 && !at.item(id) && this.sameProject(scope); attempt++) await at.refresh?.();
      if (!this.sameProject(scope) || !at.item(id)) return;
      at.select(id);
      at.sidebar?.scrollToSelection?.();
      if (start && at.sessions?.startCreated) {
        await at.sessions.startCreated(id, start.choice, start.text);
        return;
      }
      const started = Date.now();
      const focus = () => {
        const prompt = document.getElementById("history-prompt");
        const ready = prompt && prompt.offsetParent && !prompt.disabled && !prompt.readOnly && at.selected === id;
        if (ready) prompt.focus({preventScroll: true});
        else if (Date.now() - started < 4000 && at.selected === id) requestAnimationFrame(focus);
      };
      focus();
    }

    edit(id, anchor) {
      const scope = this.scope();
      const item = scope.at?.item?.(id);
      if (!item || this.pendingEstimates.has(TicketEstimate.key(scope, id))) return null;
      this.editor?.close();
      const editor = new TicketEstimate(this, scope, item, anchor);
      this.editor = editor;
      return editor.mount();
    }

    async status(id, status, reason = "") {
      const scope = this.scope();
      const item = scope.at?.item?.(id);
      if (!this.lifecycle.allowed(scope, item) || item.status === "done") return false;
      const target = status === "active" ? "in_progress" : status;
      if (target === "done") {
        this.report("Use Mark done to preview and confirm completion.");
        return false;
      }
      if (!["in_progress", "blocked", "backlog"].includes(target)) return false;
      try {
        await this.write(scope, "PATCH", target === "blocked" && reason ? {id, status: target, blocked_reason: reason}
          : {id, status: target});
        if (this.current(scope)) this.report("");
        return true;
      } catch (failure) {
        if (this.current(scope)) this.report(failure.message || "Could not change the request's status.");
        return false;
      }
    }

    async markDone(id) { return this.lifecycle.markDone(id); }

    async stopAll(id, running = []) {
      const scope = this.scope();
      const item = scope.at?.item?.(id);
      if (!this.lifecycle.allowed(scope, item)) return;
      const key = JSON.stringify([scope.project, id]);
      if (this.lifecycle.pending.has(key)) return;
      const count = running.length;
      const listed = running.slice(0, 12).map(title => "· " + title).join("\n") + (count > 12 ? `\n· and ${count - 12} more` : "");
      const confirmed = await window.TermdeckDialogs?.confirm?.(
        `Stops ${count || "the"} running ${count === 1 ? "session" : "sessions"} in “${item.title}” and its children:\n${listed}\n\n` +
        "Their history, status and results stay.", {title: "Stop running sessions?", confirmLabel: "Stop", danger: true});
      if (!confirmed || !this.lifecycle.allowed(scope, scope.at?.item?.(id))) return;
      this.lifecycle.pending.add(key);
      this.lifecycle.show(scope, "Stopping request tree…");
      try {
        const result = await scope.at.api("tickets/stop-all", {method: "POST", body: {id}});
        if (!this.sameProject(scope)) return;
        const message = result.failed ? `Stopped ${result.stopped}. Check ${result.failed} unconfirmed sessions.` :
          result.stopped ? `Stopped ${result.stopped} sessions.` : "No running sessions.";
        this.lifecycle.show(scope, message);
        if (!result.failed) setTimeout(() => {
          if (this.sameProject(scope) && this.statusError?.textContent === message) this.lifecycle.show(scope, "");
        }, 4000);
        await scope.at.refresh?.();
      } catch (failure) {
        if (this.sameProject(scope)) this.lifecycle.show(scope, failure.message || "Could not stop the request tree.");
      } finally {
        this.lifecycle.pending.delete(key);
      }
    }

    sync(event) {
      this.lifecycle.sync();
      if (event?.type === "at:data") {
        if (this.hierarchy?.items === window.AT?.items) this.hierarchy = null;
        this.reconcileFocused();
      }
      if (this.editor && !this.current(this.editor.scope)) this.editor.close(false);
      if (this.editor) queueMicrotask(() => this.editor?.position());
      this.description.sync();
    }
  }

  class EstimateGlass {
    constructor({key, badge, label, values}, choose) {
      this.values = values;
      this.column = TicketDom.node("div", "", "at-estimate-glass");
      this.column.dataset.field = key;
      const heading = TicketDom.node("span", badge, "at-estimate-badge");
      heading.title = label;
      heading.setAttribute("aria-hidden", "true");
      const cells = TicketDom.node("div", "", "at-estimate-segments");
      cells.setAttribute("role", "group");
      cells.setAttribute("aria-label", label);
      this.value = TicketDom.node("span", "", "at-estimate-value");
      this.cells = [];
      this.hover = null;
      this.previewReset = false;
      for (let index = values.length - 1; index >= 0; index--) {
        const cell = TicketDom.button("", () => choose(key, values[index]), "at-estimate-segment");
        cell.title = `${label} level ${index + 1}` + (key === "size" ? ` (${values[index]})` : "");
        cell.setAttribute("aria-label", cell.title);
        cell.addEventListener("pointerenter", event => {
          if (event.pointerType === "touch") return;
          this.previewReset = false;
          this.hover = index;
          this.paintPreview();
        });
        cell.addEventListener("focus", () => {
          this.previewReset = false;
          this.paintPreview();
        });
        cell.addEventListener("blur", () => queueMicrotask(() => this.paintPreview()));
        this.cells[index] = cell;
        cells.append(cell);
      }
      cells.addEventListener("pointerleave", () => {
        this.hover = null;
        this.paintPreview();
      });
      this.column.append(heading, cells, this.value);
    }

    paint(value, busy) {
      this.current = this.values.indexOf(value);
      this.busy = busy;
      this.value.textContent = value;
      for (const [index, cell] of this.cells.entries()) {
        cell.classList.toggle("is-filled", index <= this.current);
        cell.setAttribute("aria-pressed", String(index === this.current));
        cell.setAttribute("aria-disabled", String(busy));
      }
      this.paintPreview();
    }

    paintPreview() {
      const focus = this.cells.findIndex(cell => cell.matches(":focus-visible"));
      const target = this.busy || this.previewReset ? this.current : this.hover ?? (focus < 0 ? this.current : focus);
      for (const [index, cell] of this.cells.entries()) {
        cell.classList.toggle("is-preview-add", index > this.current && index <= target);
        cell.classList.toggle("is-preview-drop", index <= this.current && index > target);
      }
    }

    resetPreview() {
      this.hover = null;
      this.previewReset = true;
    }
  }

  class TicketEstimate {
    static metrics = [
      {key: "priority_level", badge: "P", label: "Priority", values: TicketDom.levels},
      {key: "impact", badge: "I", label: "Impact", values: TicketDom.levels},
      {key: "size", badge: "E", label: "Effort", values: TicketDom.sizes},
    ];

    static key(scope, id) { return JSON.stringify([scope.project, id]); }

    constructor(controls, scope, item, anchor) {
      this.controls = controls;
      this.scope = scope;
      this.item = item;
      this.key = TicketEstimate.key(scope, item.id);
      this.anchor = anchor?.isConnected ? anchor : this.findAnchor();
      this.form = TicketDom.isolate(TicketDom.node("form", "", "at-ticket-form at-ticket-float at-estimate-picker"));
      this.form.setAttribute("role", "dialog");
      this.form.setAttribute("aria-label", "Ticket estimates");
      this.saved = {
        priority_level: item.priority_level ?? 3, impact: item.impact ?? 3,
        size: TicketDom.sizes[TicketDom.sizeLevel(item) - 1],
      };
      this.glasses = TicketEstimate.metrics.map(metric =>
        new EstimateGlass(metric, (key, value) => void this.commit(key, value, "Select the level to retry.")));
      this.pending = null;
      this.date = TicketDom.node("input");
      this.date.type = "date";
      this.date.value = item.eta_date || "";
      this.error = TicketDom.error();
      this.done = TicketDom.button("Done", () => void this.finish(), "at-ticket-primary at-estimate-done");
      this.clear = TicketDom.button("Clear", () => this.clearDate());
      this.dismiss = event => { if (!this.form.contains(event.target) && !this.anchor?.contains(event.target)) this.close(false); };
      this.reposition = () => this.position();
    }

    findAnchor() {
      const active = document.activeElement;
      return [...document.querySelectorAll("[data-at-ticket-edit]")]
        .find(node => node.dataset.atTicketEdit === this.item.id)
        || (active !== document.body && !this.form?.contains(active) ? active : null)
        || document.getElementById("bottombar");
    }

    mount() {
      const row = TicketDom.node("div", "", "at-estimate-glasses");
      row.append(...this.glasses.map(glass => glass.column));
      this.date.addEventListener("click", () => this.showDate());
      this.date.addEventListener("keydown", event => {
        if (event.altKey && event.key === "ArrowDown" && this.showDate()) event.preventDefault();
      });
      const dates = TicketDom.node("div", "", "at-ticket-date-row");
      dates.append(TicketDom.label("End date", this.date), this.clear);
      this.form.append(row, dates, this.error, this.done);
      this.form.addEventListener("submit", event => event.preventDefault());
      this.form.addEventListener("keydown", event => {
        if (event.key === "Escape") { event.preventDefault(); this.close(); }
      });
      document.body.append(this.form);
      this.paint();
      this.position();
      this.glasses[0].cells[this.saved.priority_level - 1].focus({preventScroll: true});
      document.addEventListener("pointerdown", this.dismiss, true);
      window.addEventListener("resize", this.reposition);
      window.addEventListener("scroll", this.reposition, true);
      return this.form;
    }

    position() {
      if (!this.anchor?.isConnected) this.anchor = this.findAnchor();
      const bounds = this.anchor?.getBoundingClientRect();
      if (!bounds) return;
      const form = this.form.getBoundingClientRect();
      const limit = 8;
      const left = Math.max(limit, Math.min(bounds.left, window.innerWidth - form.width - limit));
      const below = bounds.bottom + limit;
      const preferred = below + form.height > window.innerHeight ? bounds.top - form.height - limit : below;
      const top = Math.max(limit, Math.min(preferred, window.innerHeight - form.height - limit));
      this.form.style.left = left + "px";
      this.form.style.top = top + "px";
    }

    showDate() {
      try {
        if (typeof this.date.showPicker !== "function") return false;
        this.date.showPicker();
        return true;
      } catch (failure) {
        if (!(failure instanceof DOMException)) throw failure;
        return false;
      }
    }

    active() {
      return this.form.isConnected && this.controls.editor === this && this.controls.current(this.scope);
    }

    paint() {
      const busy = this.pending !== null;
      for (const [index, {key}] of TicketEstimate.metrics.entries()) {
        this.glasses[index].paint(this.pending?.key === key ? this.pending.value : this.saved[key], busy);
      }
      for (const button of [this.done, this.clear]) button.setAttribute("aria-disabled", String(busy));
      this.date.readOnly = this.pending?.key === "eta_date";
    }

    clearDate() {
      if (!this.active() || this.pending) return;
      this.date.value = "";
      this.date.focus({preventScroll: true});
    }

    async finish() {
      if (!this.active() || this.pending) return;
      if (!this.date.reportValidity()) return;
      const date = this.date.value || null;
      if (date === (this.item.eta_date || null)
        || await this.commit("eta_date", date, "Use Done to retry.")) {
        if (this.active()) this.close();
      }
    }

    async commit(key, value, retry) {
      if (!this.active() || this.pending || this.controls.pendingEstimates.has(this.key)) return false;
      this.controls.pendingEstimates.add(this.key);
      this.pending = {key, value};
      this.error.textContent = "";
      this.paint();
      try {
        await this.controls.write(this.scope, "PATCH", {id: this.item.id, [key]: value});
        if (key !== "eta_date") this.saved[key] = value;
        return true;
      } catch (failure) {
        if (this.active()) {
          for (const glass of this.glasses) glass.resetPreview();
          this.error.textContent = (failure.message || "Could not save estimate.") + " " + retry;
        }
        return false;
      } finally {
        this.pending = null;
        this.controls.pendingEstimates.delete(this.key);
        if (this.active()) {
          this.paint();
          this.position();
        }
      }
    }

    close(restoreFocus = true) {
      this.form.remove();
      document.removeEventListener("pointerdown", this.dismiss, true);
      window.removeEventListener("resize", this.reposition);
      window.removeEventListener("scroll", this.reposition, true);
      if (this.controls.editor === this) this.controls.editor = null;
      if (restoreFocus) (this.anchor?.isConnected ? this.anchor : this.findAnchor())?.focus({preventScroll: true});
    }
  }

  class TicketDescription {
    constructor(controls) {
      this.controls = controls;
      this.drafts = new Map();
      this.key = null;
      this.open = false;
      this.rendered = "";
      this.layoutApp = null;
    }

    install(native) {
      const description = this;
      for (const [name, action] of [
        ["toggleSessionDescriptionEditor", "toggle"],
        ["openSessionDescriptionEditor", "show"],
        ["closeSessionDescriptionEditor", "nativeClose"],
        ["scheduleSessionDescriptionSave", null],
        ["saveSessionDescriptionEditor", null],
      ]) {
        const original = native[name];
        native[name] = function (...args) {
          if (!this.agentoonDesktop) return original.apply(this, args);
          if (action && window.AT?.app === this) return description[action](this);
        };
      }
      const layout = native.applyMainLayout;
      native.applyMainLayout = function (...args) {
        if (!this.agentoonDesktop) return layout.apply(this, args);
        const previous = description.layoutApp;
        description.layoutApp = this;
        try {
          return layout.apply(this, args);
        } finally {
          description.layoutApp = previous;
          if (window.AT?.app === this) description.sync();
        }
      };
    }

    mount() {
      if (this.panel?.isConnected) return true;
      const main = document.getElementById("main");
      const bar = main?.querySelector("#bottombar");
      const button = bar?.querySelector("#session-description-toggle");
      const panel = main?.querySelector("#session-description-drawer");
      const input = panel?.querySelector("#session-description-input");
      const actions = panel?.querySelector("#session-description-actions");
      const status = actions?.querySelector("#session-description-status");
      const title = panel?.querySelector("#session-description-title");
      const label = panel?.querySelector("#session-description-session");
      if (!button || !input || !actions || !status || !title || !label) return false;

      Object.assign(this, {main, bar, button, panel, input, status, label});
      panel.classList.add("at-task-description");
      this.rendered = "";
      title.textContent = button.title = "Request description";
      button.setAttribute("aria-label", title.textContent);
      button.setAttribute("aria-controls", panel.id);
      input.setAttribute("aria-label", "Description (Markdown)");
      input.placeholder = "Request description in Markdown";
      this.preview = TicketDom.node("div", "", "at-task-description-preview");
      input.before(this.preview);
      status.setAttribute("role", "status");
      this.editButton = TicketDom.button("Edit description", () => this.edit());
      this.cancelButton = TicketDom.button("Cancel", () => this.cancel());
      this.saveButton = TicketDom.button("Save", () => void this.save());
      actions.append(this.editButton, this.cancelButton, this.saveButton);
      input.addEventListener("input", () => this.captureDraft());

      if (!this.observer) {
        this.observer = new ResizeObserver(() => this.position());
        document.addEventListener("pointerdown", event => this.dismissOutside(event), true);
        document.addEventListener("click", event => this.dismissOutside(event), true);
        document.addEventListener("keydown", event => this.escape(event), true);
      }
      this.observer.disconnect();
      this.observer.observe(main);
      this.observer.observe(bar);
      return true;
    }

    selection() {
      const scope = this.controls.scope();
      const item = this.controls.sameProject(scope) && scope.at?.item?.(scope.selected);
      const key = item ? JSON.stringify([scope.project, item.id]) : null;
      const canEdit = !!item && !scope.at.app?.readOnlyMode && item.status !== "done"
        && item.extra?.kind === "task" && item.extra?.interactive !== false;
      return {scope, item, key, canEdit};
    }

    sync() {
      if (!this.mount()) return;
      const {item, key, canEdit} = this.selection();
      if (this.key !== key) {
        this.key = key;
        this.open = false;
        this.rendered = "";
      }
      this.button.classList.toggle("hidden", !item);
      this.panel.classList.toggle("hidden", !this.open);
      this.button.classList.toggle("on", this.open);
      this.button.setAttribute("aria-pressed", String(this.open));
      this.button.setAttribute("aria-expanded", String(this.open));
      if (!this.open) return;
      this.position();
      this.label.textContent = this.label.title = item.title;
      const draft = item.status === "done" ? null : this.drafts.get(key);
      const completion = item.status === "done" ? item.extra?.completion_note : "";
      const renderKey = JSON.stringify([key, canEdit, draft ? "edit" : [item.summary, item.notes, completion]]);
      const changed = renderKey !== this.rendered;
      this.rendered = renderKey;
      this.preview.hidden = !!draft;
      this.input.hidden = !draft;
      this.editButton.hidden = !!draft || !canEdit;
      this.cancelButton.hidden = this.saveButton.hidden = !draft;
      this.cancelButton.disabled = !!draft?.busy;
      this.saveButton.disabled = this.input.readOnly = !canEdit || !!draft?.busy;
      this.status.textContent = draft?.busy ? "Saving…" : draft?.error
        || (draft && !canEdit ? "This request is no longer editable. Copy the draft before closing." : "");
      this.status.title = this.status.textContent;
      this.status.classList.toggle("at-ticket-error", !!draft?.error);
      if (!changed) return;
      if (draft) {
        this.input.value = draft.markdown;
      } else {
        this.preview.replaceChildren(TicketDom.markdown(item.summary || ""));
        TicketDom.requirements(this.preview, item.notes);
        if (completion) this.preview.append(TicketDom.node("h3", "Completion note"), TicketDom.markdown(completion));
        this.preview.scrollTop = 0;
      }
    }

    position() {
      if (!this.open || !this.panel?.isConnected) return;
      const bottom = this.main.getBoundingClientRect().bottom - this.bar.getBoundingClientRect().top;
      this.panel.style.setProperty("--at-description-bottom", Math.max(0, bottom) + "px");
    }

    show() {
      this.sync();
      if (!this.key) return;
      this.open = true;
      this.sync();
    }

    toggle() {
      if (this.open) this.dismiss();
      else this.show();
    }

    nativeClose(app) {
      if (this.layoutApp !== app) this.dismiss(this.panel?.contains(document.activeElement));
    }

    dismiss(restoreFocus = false) {
      if (!this.open) return;
      this.open = false;
      this.rendered = "";
      this.sync();
      if (restoreFocus && !this.button.classList.contains("hidden")) this.button.focus({preventScroll: true});
    }

    dismissOutside(event) {
      if (this.open && !this.panel.contains(event.target) && !this.button.contains(event.target)) this.dismiss();
    }

    escape(event) {
      if (!this.open || event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      this.dismiss(this.panel.contains(document.activeElement));
    }

    edit() {
      const {item, key, canEdit} = this.selection();
      if (!this.open || this.key !== key || !canEdit) return;
      const previous = item.summary || "";
      this.drafts.set(key, {previous, markdown: previous, error: "", busy: false});
      this.sync();
      this.input.focus({preventScroll: true});
    }

    captureDraft() {
      const draft = this.drafts.get(this.key);
      if (this.open && draft && !draft.busy && !this.input.readOnly) draft.markdown = this.input.value;
    }

    cancel() {
      const draft = this.drafts.get(this.key);
      if (!this.open || !draft || draft.busy) return;
      this.drafts.delete(this.key);
      this.sync();
      if (!this.editButton.hidden) this.editButton.focus({preventScroll: true});
    }

    async save() {
      const {scope, item, key, canEdit} = this.selection();
      const draft = this.drafts.get(key);
      if (!this.open || this.key !== key || !canEdit || !draft || draft.busy) return;
      draft.markdown = this.input.value;
      if (!draft.markdown.trim()) {
        draft.error = "The request description cannot be empty.";
        this.sync();
        return;
      }
      draft.busy = true;
      draft.error = "";
      this.sync();
      try {
        await this.controls.write(scope, "PATCH", {
          id: item.id, field: "summary", previous: draft.previous, markdown: draft.markdown,
        });
        this.drafts.delete(key);
      } catch (failure) {
        draft.error = failure.message || "Could not save description.";
      } finally {
        draft.busy = false;
        if (this.open && this.key === key && this.selection().key === key) this.sync();
      }
    }
  }

  const tickets = new TicketControls();
  if (typeof TermdeckApp !== "undefined") tickets.description.install(TermdeckApp.prototype);
  const sync = event => {
    if (!window.AT) return;
    window.AT.tickets = tickets;
    tickets.sync(event);
  };
  for (const event of ["at:ready", "at:data", "at:select", "resize"]) window.addEventListener(event, sync);
  sync();
})();
