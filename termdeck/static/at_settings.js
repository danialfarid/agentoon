(() => {
  "use strict";

  class DesktopSettings {
    constructor(at) {
      this.at = at;
      this.panel = document.createElement("section");
      this.panel.id = "at-settings-panel";
      this.panel.hidden = true;
      this.panel.setAttribute("role", "dialog");
      this.panel.setAttribute("aria-labelledby", "at-settings-title");
      this.panel.innerHTML = `
        <header><div class="at-settings-heading"><strong id="at-settings-title"></strong><span data-project-context></span></div>
          <div class="at-controls"><button type="button" data-menu>‹ Settings</button><button type="button" data-close aria-label="Close">×</button></div></header>
        <div role="status"></div>
        <fieldset></fieldset>`;
      document.body.append(this.panel);
      this.content = this.panel.querySelector("fieldset");
      this.status = this.panel.querySelector("[role=status]");
      this.drafts = new Map();
      this.panel.querySelector("[data-close]").onclick = () => this.close();
      this.panel.querySelector("[data-menu]").onclick = () => this.returnToMenu();
      document.addEventListener("pointerdown", event => {
        if (!this.panel.hidden && !this.panel.contains(event.target) &&
            !event.target.closest("#context-menu")) this.close(false);
      }, true);
      document.addEventListener("keydown", event => {
        if (event.key !== "Escape" || this.panel.hidden || this.at.app.statsMaintenanceMenuOpen?.()) return;
        event.preventDefault();
        event.stopPropagation();
        this.close();
      }, true);
    }

    mount() {
      this.gear = document.getElementById("settings-gear");
      if (this.project === this.at.project) return;
      this.close(false);
      this.project = this.at.project;
    }

    close(focus = true) {
      this.captureDraft?.();
      this.captureDraft = null;
      this.operation = null;
      this.content.disabled = false;
      this.panel.hidden = true;
      this.page = null;
      if (focus) (this.returnTo?.isConnected ? this.returnTo : this.gear)?.focus();
    }

    returnToMenu() {
      this.close(false);
      if (!this.gear) return;
      this.at.app.openSettingsPopover(this.gear);
      document.querySelector("#settings-popover button:enabled")?.focus({preventScroll: true});
    }

    show(title, page) {
      this.captureDraft?.();
      this.captureDraft = null;
      this.returnTo = page === "add" ? document.activeElement : this.gear;
      this.page = page;
      this.operation = null;
      this.content.disabled = false;
      this.panel.classList.remove("at-prompt-editor");
      this.content.replaceChildren();
      this.feedback("");
      this.panel.querySelector("strong").textContent = title;
      const scope = this.panel.querySelector("[data-project-context]");
      scope.textContent = title === "Add project" ? "" : this.project || "";
      scope.hidden = !scope.textContent;
      this.panel.querySelector("[data-menu]").hidden = page === "add";
      document.getElementById("settings-popover")?.classList.add("hidden");
      this.panel.hidden = false;
      this.panel.querySelector("[data-close]").focus();
    }

    draftKey(kind, ...scope) {
      return "agentoon.settings.draft." + JSON.stringify([this.project, kind, ...scope]);
    }

    readDraft(key) {
      if (this.drafts.has(key)) return this.drafts.get(key);
      try { return JSON.parse(sessionStorage.getItem(key) || "null"); } catch { return null; }
    }

    writeDraft(key, draft) {
      this.drafts.set(key, draft);
      try {
        if (draft) sessionStorage.setItem(key, JSON.stringify(draft));
        else sessionStorage.removeItem(key);
      } catch {}
    }

    feedback(message, error = false) {
      this.status.textContent = message;
      this.status.classList.toggle("at-failure", error);
      this.panel.scrollTop = 0;
    }

    async run(action) {
      if (this.operation) return;
      const operation = this.operation = {};
      const current = () => this.operation === operation && this.at.project === this.project &&
        (!("projectSlug" in this.at.app) || (this.at.app.projectSlug || "") === this.project);
      if (!current()) {
        this.close(false);
        await this.at.refresh();
        return;
      }
      const focused = document.activeElement;
      this.content.disabled = true;
      this.feedback("Working…");
      try {
        const message = await action(current);
        if (current()) this.feedback(message || "");
      } catch (error) {
        if (current()) this.feedback(error.message, true);
      } finally {
        if (current()) {
          this.operation = null;
          this.content.disabled = false;
          if (document.activeElement === document.body && !this.panel.hidden) {
            const fallback = this.content.querySelector("button:enabled,select:enabled");
            (focused?.isConnected && !focused.disabled ? focused : fallback || this.gear).focus();
          }
        }
      }
    }

    post(action, body) {
      return this.at.api("settings/" + action, {method: "POST", body});
    }

    prompts() {
      this.show("Project prompts", "prompts");
      this.panel.classList.add("at-prompt-editor");
      this.content.innerHTML = `
        <output></output>
        <label>Instruction file<select data-section></select></label>
        <textarea spellcheck="false" aria-label="Project instruction text"></textarea>
        <div class="at-controls"><button data-save class="at-primary">Save for project</button>
          <button data-discard>Reset edits</button><button data-reset>Use default</button><span data-source></span></div>
        <p>New projects use .oo/prompts for overrides. Legacy projects use .agentoon/prompts.
          Changes apply to new sessions. Keep template variables. Text inside &lt;!-- … --&gt; stays local.
          The provider file runs first, followed by permissions.md, the active mode and role instructions.
          Run <code>agentoon prompts check</code> after CLI upgrades to compare the provider originals.</p>
        <details><summary>Bundled instruction</summary><pre data-default></pre></details>`;
      const field = selector => this.content.querySelector(selector);
      const select = field("[data-section]"), editor = field("textarea");
      let saved, revision;
      const key = section => this.draftKey("prompt", section);
      const remember = () => {
        if (!saved) return;
        this.writeDraft(key(saved.section), editor.value !== saved.content ? {content: editor.value, revision} : null);
      };
      this.captureDraft = remember;
      editor.oninput = remember;
      const render = result => {
        saved = result;
        select.value = result.section;
        field("output").textContent = result.path || "prompts/" + result.section + ".md";
        field("[data-source]").textContent = result.custom ? "Project override" : "Bundled";
        field("[data-reset]").disabled = !result.custom;
        const draft = this.readDraft(key(result.section));
        const restored = draft && draft.content !== result.content;
        editor.value = restored ? draft.content : result.content;
        revision = restored ? draft.revision : result.revision;
        if (!restored) this.writeDraft(key(result.section), null);
        field("[data-default]").textContent = result.default;
        if (restored) return revision !== result.revision
          ? "Draft restored. The saved instruction changed. Reset edits to load the current version."
          : "Unsaved instruction restored.";
      };
      const load = section => this.run(async current => {
        const result = await this.at.api("settings/prompts?section=" + encodeURIComponent(section));
        if (!current()) return;
        select.replaceChildren(...result.sections.map(name => new Option(name + ".md", name)));
        return render(result);
      });
      select.onchange = () => {
        if (!saved) return;
        const name = select.value;
        select.value = saved.section;
        remember();
        load(name);
      };
      const save = content => this.run(async current => {
        if (!saved) return;
        const result = await this.post("prompts", {section: saved.section, revision, content});
        if (current()) {
          this.writeDraft(key(saved.section), null);
          render(result);
        }
        return content === null ? "Using bundled instruction." : "Project instruction saved.";
      });
      field("[data-save]").onclick = () => save(editor.value);
      field("[data-discard]").onclick = () => {
        if (!saved) return;
        this.writeDraft(key(saved.section), null);
        render(saved);
        this.feedback("Saved instruction loaded.");
      };
      field("[data-reset]").onclick = () => {
        if (saved && confirm("Remove this project override and use the bundled file?")) save(null);
      };
      load("coordinate");
    }

    add(kind) {
      if (!["project", "domain"].includes(kind)) return;
      const project = kind === "project";
      this.show(project ? "Add project" : "Add domain", "add");
      this.content.innerHTML = `
        <label>Folder<select><option value="existing">Existing folder</option>
          <option value="new">Create new folder</option></select></label>
        <button data-choose>Choose folder…</button>
        <output></output><div class="at-folders"></div>
        <label hidden>New name<input type="text" autocomplete="off"></label>
        <p></p><div class="at-controls"><button data-cancel>Cancel</button>
          <button class="at-primary" disabled></button></div>`;
      const field = selector => this.content.querySelector(selector);
      const mode = field("select"), leaf = field("input"), choose = field("[data-choose]");
      const confirm = field(".at-primary"), list = field(".at-folders");
      let choice = null, path = "";
      const creating = () => mode.value === "new";
      const update = () => {
        leaf.parentElement.hidden = !creating();
        choose.hidden = !project;
        choose.textContent = creating() ? "Choose parent…" : "Choose folder…";
        field("output").textContent = project ? choice?.directory || "" : this.project + "/" + path;
        const initialize = project && choice && !choice.configured;
        field("p").textContent = initialize ? "Initialize Agentoon here with .oo/settings.toml, coding standards and memory. New requests and prompt overrides use .oo/requests and .oo/prompts." :
          project ? "" : "Adds missing knowledge and memory files without replacing existing content.";
        confirm.textContent = initialize ? "Initialize & add" : "Add " + kind;
        confirm.disabled = (project ? !choice : !path && !creating()) || (creating() && !leaf.value.trim());
      };
      const browse = target => this.run(async current => {
        const data = await this.at.api("settings/folders?path=" + encodeURIComponent(target));
        if (!current()) return;
        path = target;
        list.replaceChildren();
        for (const name of [...(path ? [".."] : []), ...data.folders]) {
          const button = document.createElement("button");
          button.textContent = name === ".." ? "↑ Parent" : name + "/";
          button.onclick = () => browse(name === ".." ? path.split("/").slice(0, -1).join("/") : [path, name].filter(Boolean).join("/"));
          list.append(button);
        }
        update();
      });
      mode.onchange = () => { choice = null; update(); };
      leaf.oninput = update;
      choose.onclick = () => this.run(async current => {
        choice = null;
        update();
        const result = await this.post("choose", {kind: creating() ? "parent" : "project"});
        if (!current() || result.cancelled) return "No folder selected.";
        choice = result;
        update();
      });
      field("[data-cancel]").onclick = () => this.close();
      confirm.onclick = () => this.run(async current => {
        const name = creating() ? leaf.value : null;
        if (project) {
          const body = {token: choice.token, initialize: !choice.configured, leaf: name};
          choice = null;
          update();
          const result = await this.post(kind, body);
          if (!current()) return;
          await this.at.app.loadProjects();
          if (current()) window.location.assign("/p/" + encodeURIComponent(result.name));
        } else {
          const result = await this.post(kind, {path, leaf: name});
          if (!current()) return;
          await this.at.refresh();
          if (!current()) return;
          this.panel.classList.remove("at-prompt-editor");
      this.content.replaceChildren();
          return "Domain ready: " + result.domain;
        }
      });
      update();
      mode.focus();
      if (!project) browse("");
    }
  }

  const mount = () => {
    if (!window.AT) return;
    window.AT.settings ??= new DesktopSettings(window.AT);
    window.AT.settings.mount();
  };
  for (const event of ["at:ready", "at:data"]) window.addEventListener(event, mount);
  mount();
})();
