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
        <header><strong id="at-settings-title"></strong><button type="button" aria-label="Close">×</button></header>
        <div role="status"></div>
        <fieldset></fieldset>
        <div class="at-machine"><span>Resources</span></div>`;
      document.body.append(this.panel);
      this.content = this.panel.querySelector("fieldset");
      this.status = this.panel.querySelector("[role=status]");
      this.machine = this.panel.querySelector(".at-machine");
      this.panel.querySelector("header button").onclick = () => this.close();
      document.addEventListener("pointerdown", event => {
        if (!this.panel.hidden && !this.panel.contains(event.target) && !this.gear.contains(event.target) &&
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
      if (!this.gear?.isConnected) {
        const native = document.getElementById("settings-gear");
        let slot = document.getElementById("at-settings");
        if (!slot) {
          slot = document.createElement("button");
          slot.id = "at-settings";
          if (native) native.before(slot);
          else document.body.append(slot);
        }
        this.gear = slot.matches("button") ? slot : slot.appendChild(document.createElement("button"));
        this.gear.type = "button";
        this.gear.title = "Agentoon settings";
        this.gear.setAttribute("aria-label", this.gear.title);
        this.gear.setAttribute("aria-haspopup", "dialog");
        this.gear.setAttribute("aria-controls", this.panel.id);
        this.gear.setAttribute("aria-expanded", "false");
        this.gear.innerHTML = '<span class="codicon codicon-settings" aria-hidden="true"></span>';
        this.gear.onclick = () => this.panel.hidden ? this.open() : this.close();
      }
      const stats = document.getElementById("bottombar-stats");
      if (stats && stats.parentNode !== this.machine) this.machine.append(stats);
      if (this.project === this.at.project) return;
      this.close(false);
      this.project = this.at.project;
      document.documentElement.style.removeProperty("--at-text-size");
      if (this.project) this.load();
    }

    close(focus = true) {
      this.operation = null;
      this.content.disabled = false;
      this.panel.hidden = true;
      this.gear.setAttribute("aria-expanded", "false");
      if (focus) (this.returnTo?.isConnected ? this.returnTo : this.gear).focus();
    }

    show(title, adding = false) {
      if (this.panel.hidden) this.returnTo = adding ? document.activeElement : this.gear;
      this.operation = null;
      this.content.disabled = false;
      this.panel.classList.remove("at-prompt-editor");
      this.content.replaceChildren();
      this.feedback("");
      this.panel.querySelector("strong").textContent = title;
      this.machine.hidden = adding;
      this.panel.hidden = false;
      this.gear.setAttribute("aria-expanded", "true");
      this.panel.querySelector("header button").focus();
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
      this.show("Project prompts", true);
      this.panel.classList.add("at-prompt-editor");
      this.content.innerHTML = `
        <div class="at-controls"><button data-back>‹ Settings</button><output></output></div>
        <label>Instruction file<select data-section></select></label>
        <textarea spellcheck="false" aria-label="Project instruction text"></textarea>
        <div class="at-controls"><button data-save class="at-primary">Save for project</button>
          <button data-reset>Use default</button><span data-source></span></div>
        <p>Changes apply to new sessions. Keep template variables. Text inside &lt;!-- … --&gt; stays local.
          The provider file runs first, followed by permissions.md, the active mode and role instructions.
          Run <code>agentoon prompts check</code> after CLI upgrades to compare the provider originals.</p>
        <details><summary>Bundled instruction</summary><pre data-default></pre></details>`;
      const field = selector => this.content.querySelector(selector);
      const select = field("[data-section]"), editor = field("textarea");
      let saved;
      const render = result => {
        saved = result;
        select.value = result.section;
        field("output").textContent = ".agentoon/prompts/" + result.section + ".md";
        field("[data-source]").textContent = result.custom ? "Project override" : "Bundled";
        field("[data-reset]").disabled = !result.custom;
        editor.value = result.content;
        field("[data-default]").textContent = result.default;
      };
      const dirty = () => saved && editor.value !== saved.content;
      const load = section => this.run(async current => {
        const result = await this.at.api("settings/prompts?section=" + encodeURIComponent(section));
        if (!current()) return;
        select.replaceChildren(...result.sections.map(name => new Option(name + ".md", name)));
        render(result);
      });
      select.onchange = () => {
        const name = select.value;
        select.value = saved.section;
        if (!dirty() || confirm("Discard unsaved changes to this file?")) load(name);
      };
      field("[data-back]").onclick = () => {
        if (!dirty() || confirm("Discard unsaved changes to this file?")) this.open();
      };
      const save = content => this.run(async current => {
        const result = await this.post("prompts", {section: saved.section, revision: saved.revision, content});
        if (current()) render(result);
        return content === null ? "Using bundled instruction." : "Project instruction saved.";
      });
      field("[data-save]").onclick = () => save(editor.value);
      field("[data-reset]").onclick = () => {
        if (confirm("Remove this project override and use the bundled file?")) save(null);
      };
      load("coordinate");
    }

    open() {
      this.show("Agentoon settings");
      this.content.innerHTML = `
        <div class="at-controls"><button data-theme>Themes &amp; fonts</button>
          <button data-prompts>Prompts</button><button data-project>+ Project</button><button data-domain>+ Domain</button></div>
        <div data-recovery hidden>
          <p>Reconnect the folder and reopen settings, or load .agentoon in this project for settings and
            future status updates. No files will be moved.</p>
          <button class="at-primary">Return to project storage</button>
        </div>
        <div data-preferences hidden>
          <label>Agentoon text (px)<input type="number" min="13" max="22" required></label>
          <div class="at-controls"><button data-save class="at-primary">Save</button>
            <button data-export>Export saved</button><button data-import>Import…</button>
            <input type="file" accept=".json,application/json" hidden></div>
          <label>Storage<select>
            <option value="project">Project · .agentoon</option>
            <option value="home">~/.agentoon/projects/…</option>
            <option value="custom">Choose folder…</option>
          </select></label>
          <output></output>
          <p>Switch loads the destination’s settings.json and directs future status.md updates there.
            Nothing moves. Tasks and memory stay in the project. Export includes only saved Agentoon preferences.</p>
          <button data-switch>Switch storage</button>
        </div>`;
      const field = selector => this.content.querySelector(selector);
      field("[data-prompts]").onclick = () => this.prompts();
      field("[data-theme]").onclick = () => {
        this.close();
        this.at.app.openSettingsPopover(document.getElementById("settings-gear") || this.gear);
      };
      for (const kind of ["project", "domain"]) field("[data-" + kind + "]").onclick = () => this.add(kind);
      this.size = field("[type=number]");
      this.storage = field("select");
      this.storage.onchange = () => this.feedback("Switch storage to load the destination. Unsaved edits won’t move.");
      field("[data-save]").onclick = () => this.run(async current => {
        if (this.storage.value !== this.saved.location) throw new Error("Switch storage or reselect the current location before saving.");
        if (!Number.isInteger(this.size.valueAsNumber) || this.size.valueAsNumber < 13 || this.size.valueAsNumber > 22)
          throw new Error("Choose a whole number from 13 to 22.");
        const body = {revision: this.saved.revision, settings: {version: 1, text_size: this.size.valueAsNumber}};
        const saved = await this.at.api("settings", {method: "PUT", body});
        if (current()) this.apply(saved);
        return "Settings saved.";
      });
      field("[data-export]").onclick = () => this.download();
      const file = field("[type=file]");
      field("[data-import]").onclick = () => file.click();
      file.onchange = () => this.run(async current => {
        const selected = file.files[0];
        file.value = "";
        if (!selected) return;
        if (selected.size > 8192) throw new Error("Choose a settings file up to 8 KiB.");
        const source = new TextDecoder("utf-8", {fatal: true}).decode(await selected.arrayBuffer());
        if (!current()) return;
        const imported = await this.post("review", {source});
        if (current()) this.size.value = imported.text_size;
        return `Review import: ${imported.text_size} px. Save to apply.`;
      });
      field("[data-switch]").onclick = () => this.run(async current => {
        const body = {location: this.storage.value, revision: this.saved.revision};
        if (body.location === "custom") {
          const choice = await this.post("choose", {kind: "custom"});
          if (!current() || choice.cancelled) return "Storage unchanged.";
          body.token = choice.token;
        }
        const saved = await this.post("switch", body);
        if (current()) this.apply(saved);
        return "Destination settings loaded.";
      });
      this.load();
    }

    load() {
      this.run(async current => {
        const saved = await this.at.api("settings");
        if (!current()) return;
        if (!saved.recovery_revision) return this.apply(saved);
        this.gear.title = "Agentoon settings · External storage unavailable";
        if (this.panel.hidden) return;
        const recovery = this.content.querySelector("[data-recovery]");
        recovery.hidden = false;
        recovery.querySelector("button").onclick = () => this.run(async current => {
          const local = await this.post("recover", {recovery_revision: saved.recovery_revision});
          if (current()) this.apply(local);
          return "Project settings loaded. External files were not changed.";
        });
        throw new Error("External storage is unavailable or unsafe: " + saved.directory);
      });
    }

    apply(saved) {
      this.saved = saved;
      this.gear.title = "Agentoon settings";
      document.documentElement.style.setProperty("--at-text-size", saved.settings.text_size + "px");
      if (this.panel.hidden) return;
      this.content.querySelector("[data-recovery]").hidden = true;
      this.content.querySelector("[data-preferences]").hidden = false;
      this.size.value = saved.settings.text_size;
      this.storage.value = saved.location;
      this.content.querySelector("output").textContent = saved.directory;
    }

    download() {
      const link = document.createElement("a");
      link.download = "agentoon-settings.json";
      link.href = URL.createObjectURL(new Blob([JSON.stringify(this.saved.settings, null, 2) + "\n"],
        {type: "application/json"}));
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }

    add(kind) {
      if (!["project", "domain"].includes(kind)) return;
      const project = kind === "project";
      this.show(project ? "Add project" : "Add domain", true);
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
        field("p").textContent = initialize ? "Initialize Agentoon here: add agentoon.toml, tasks, coding standards and memory if missing." :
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
