const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

class DrawerFixture {
  async install(page, preference) {
    const assets = path.join(__dirname, "../termdeck/static");
    const shell = readFileSync(path.join(assets, "index.html"), "utf8");
    const html = shell.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
      .replace("<html ", '<html data-agentoon-desktop="" ');
    const data = {
      tickets: {items: [{id: "first", title: "Investigate a long task title in the project drawer", status: "backlog",
        size: "M", impact: 3, priority_level: 3, extra: {kind: "task"}}], domains: ["data"], preferences: {}},
      "settings/prompts": {section: "coordinate", sections: ["coordinate"], revision: "p1", content: "Coordinate", default: "Coordinate", custom: false},
      questions: {questions: []},
    };
    const legacySettings = [];
    await page.route("**/*", route => {
      const request = route.request(), {pathname} = new URL(request.url());
      if (pathname === "/api/at/tickets" && request.method() === "POST") {
        return route.fulfill({status: 201, json: {id: "created"}});
      }
      if (request.method() !== "GET") return route.abort();
      if (pathname === "/p/fixture") return route.fulfill({contentType: "text/html", body: html});
      if (pathname.startsWith("/filebrowser/static/")) {
        return route.fulfill({path: path.join(__dirname, "..", pathname)});
      }
      if (pathname.startsWith("/static/")) return route.fulfill({path: path.join(assets, pathname.slice(8))});
      if (pathname === "/api/at/settings") legacySettings.push(pathname);
      const payload = data[pathname.replace(/^\/api\/at\//, "")];
      return payload ? route.fulfill({json: payload}) : route.abort();
    });
    await page.goto("http://fixture.invalid/p/fixture");
    for (const [, url] of shell.matchAll(/<script src="([^"]+)"/g)) {
      if (url === "/static/at_core.js") {
        await page.evaluate(width => {
          TermdeckApp.prototype.init = async function () {
            this.settings.sidebar_width = this.persistedSettings.sidebar_width = width;
            this.projects = [{name: "fixture", root: "/fixture"}];
            this.updateHeaderPickerDisplay("project");
            this.initializeMobileSidebar();
            this.initFontSampleEditor();
            this.saveSettings = () => {};
            this.applySettings({fitTerminals: false});
            this.$("settings-gear").onclick = event => {
              const pop = this.$("settings-popover");
              if (pop.classList.contains("hidden")) this.openSettingsPopover(event.currentTarget);
              else pop.classList.add("hidden");
            };
            this.finishInitialPageContentLoading();
          };
        }, preference);
      }
      if ((url.startsWith("/static/app") && url !== "/static/app_boot.js") ||
          url.startsWith("/static/at_") || url.endsWith("/file_browser_shared.js")) {
        await page.addScriptTag({url});
      }
    }
    await page.evaluate(async () => {
      window.app = new TermdeckApp();
      await app.init();
      await AT.refresh();
      await document.fonts.ready;
    });
    assert.equal(await page.locator("#at-tree .at-task-title").count(), 1);
    assert.deepEqual(legacySettings, []);
  }

  async measure(page, preference, expected) {
    const size = await page.evaluate(() => {
      const drawer = app.$("sidebar"), rect = drawer.getBoundingClientRect();
      return {
        viewport: innerWidth, width: rect.width, right: rect.right, strip: innerWidth - rect.right,
        inline: [drawer.style.width, drawer.style.minWidth],
        saved: [app.settings.sidebar_width, app.persistedSettings.sidebar_width],
        overflow: [drawer, document.body, document.documentElement].map(el => el.scrollWidth - el.clientWidth),
      };
    });
    console.log(`Viewport ${size.viewport}px: ${preference}px preference → ${size.width}px drawer, right ${size.right}px, ` +
      `${size.strip}px outside, overflow [${size.overflow}]`);
    assert.deepEqual(size.inline, [preference + "px", preference + "px"]);
    assert.deepEqual(size.saved, [preference, preference]);
    assert.equal(size.width, expected);
    assert.equal(size.right, expected);
    assert.deepEqual(size.overflow, [0, 0, 0]);
  }

  async reachable(page, selectors) {
    for (const selector of selectors) {
      const control = page.locator(selector);
      const bounds = await control.evaluate(element => {
        const {left, top, width, height, right, bottom} = element.getBoundingClientRect();
        const edge = element.closest("#sidebar")?.getBoundingClientRect().right ?? innerWidth;
        const target = document.elementFromPoint(left + width / 2, top + height / 2);
        return {left, right, reachable: width > 0 && height > 0 && left >= 0 && top >= 0 &&
          right <= edge && bottom <= innerHeight && element.contains(target) && !element.disabled};
      });
      assert.ok(bounds.reachable, selector + " " + JSON.stringify(bounds));
    }
  }

  async check(browser, width, preference = 514) {
    const mobile = width <= 900;
    const page = await browser.newPage({viewport: {width, height: 812}, isMobile: mobile, hasTouch: mobile});
    const errors = [];
    page.on("pageerror", error => { errors.push(error.message); console.error(error.stack); });
    page.setDefaultTimeout(4000);
    await this.install(page, preference);
    if (mobile) await page.locator("#mobile-sidebar-toggle").tap();
    const expected = mobile ? Math.min(width - 44, preference) : preference;
    await this.measure(page, preference, expected);
    const navigation = ["#project-select", "#at-domain-row .at-dropdown", "#project-terminal-search-btn",
      "[aria-label='New request in Active']", "[aria-label='New request in Backlog']",
      "#at-insights button", "#at-request-controls [aria-label='Active only']",
      "#view-terminals", "#view-project", "#view-search", "#view-git", "#keys-btn", "#settings-gear",
      "[aria-label='Add project or domain']"];
    if (mobile) navigation.push("#mobile-sidebar-pin", "#mobile-sidebar-collapse");
    await this.reachable(page, navigation);
    assert.equal(await page.locator("#at-settings").count(), 0);
    if (!mobile) {
      await page.locator("#settings-gear").click();
      assert.equal(await page.getByLabel("Role icon style").count(), 0);
      assert.equal(await page.getByRole("button", {name: "Project settings", exact: true}).count(), 0);
      const role = page.locator("#at-tree .at-kind");
      assert.equal(await role.locator("svg circle").getAttribute("r"), "5");
      await page.locator(".settings-font-size-row button.theme-toggle").click();
      const samples = page.locator("#font-samples-list");
      const range = page.locator("#font-samples-range");
      const reset = page.locator("#font-samples-reset");
      const checkSize = async (key, label, value, target, property) => {
        await samples.locator(`[data-key="${key}"]`).click();
        assert.ok((await samples.locator(`[data-key="${key}"]`).textContent()).includes(label));
        const before = await target.evaluate((el, prop) => getComputedStyle(el)[prop], property);
        await range.evaluate((el, size) => { el.value = size; el.dispatchEvent(new Event("input")); }, value);
        assert.notEqual(await target.evaluate((el, prop) => getComputedStyle(el)[prop], property), before);
        await reset.click();
        assert.equal(await target.evaluate((el, prop) => getComputedStyle(el)[prop], property), before);
      };
      await checkSize("sidebar_font_size", "Request list", "24", page.locator("#at-tree .at-task-title"), "fontSize");
      await checkSize("terminal_icon_size", "Role icons", "18", role, "width");
      assert.equal(await page.locator("#font-samples-preview .at-role-icon svg").count(), 5);
      await checkSize("system_font_size", "Menus / dialogs", "20", page.locator("#at-sidebar"), "fontSize");
      await samples.locator('[data-key="terminal_font_size"]').click();
      assert.match(await page.locator("#font-samples-selection-label").textContent(), /Transcript/);
      assert.match(await page.locator("#font-samples-preview").textContent(), /Review the current feature cache/);
      await page.keyboard.press("Escape");
    }
    for (const section of ["Active", "Backlog"]) {
      await page.getByRole("button", {name: "New request in " + section}).click();
      const form = page.locator("#at-tree .at-ticket-create");
      await form.getByLabel("Title").fill("Request in " + section);
      await form.getByLabel("Description").fill("Verify placement");
      const sent = page.waitForRequest(request => request.method() === "POST" &&
        new URL(request.url()).pathname === "/api/at/tickets");
      await form.getByRole("button", {name: "Create", exact: true}).click();
      assert.equal((await sent).postDataJSON().status, section.toLowerCase());
      await form.waitFor({state: "detached"});
    }
    if (mobile) {
      await page.locator("[aria-label='Add project or domain']").tap();
      await page.locator(".at-sidebar-popup [aria-label='Add project…']").tap();
      await page.locator("#at-settings-panel [data-choose]").waitFor();
      await page.locator("#at-settings-panel [data-cancel]").tap();
      await page.locator("#settings-gear").tap();
      await page.getByRole("button", {name: "Project prompts", exact: true}).tap();
      await page.locator("#at-settings-panel [data-save]").waitFor();
      await page.locator("#at-settings-panel [data-close]").tap();
      assert.ok(await page.evaluate(() => [1, 22, 43].every(offset =>
        document.elementFromPoint(innerWidth - offset, innerHeight / 2)?.closest("#main"))));
      await page.touchscreen.tap(width - 22, page.viewportSize().height / 2);
      await page.locator("#sidebar").waitFor({state: "hidden"});
      await this.reachable(page, ["#mobile-sidebar-toggle", "#mobile-display-smaller", "#mobile-display-larger",
        "#mobile-history-filter-toggle", "#mobile-notebook-toggle"]);
      await page.locator("#mobile-sidebar-toggle").tap();
      await page.locator("#mobile-sidebar-collapse").tap();
      await page.locator("#mobile-sidebar-toggle").tap();
      await page.evaluate(() => app.applySettings({fitTerminals: false}));
      await this.measure(page, preference, expected);
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
}

class SettingsFixture {
  async install(page) {
    const assets = path.join(__dirname, "..", "termdeck", "static");
    await page.route("**/*", route => route.fulfill({contentType: "text/html", body: `
      <html data-agentoon-desktop><body>
      <button id="settings-gear" aria-label="Settings" style="position:fixed; bottom:8px">Settings</button>
      <div id="settings-popover" class="hidden"></div><div id="context-menu" class="hidden"></div>
      <div id="bottombar"><div id="bottombar-stats" tabindex="0"><span id="stat-text"></span>
      <canvas id="stat-spark" width="36" height="20"></canvas></div></div></body></html>`}));
    await page.goto("http://fixture.invalid/p/one");
    for (const css of ["style.css", "at_core.css", "at_tickets.css", "at_usage.css", "at_settings.css", "at_questions.css"]) {
      await page.addStyleTag({path: path.join(assets, css)});
    }
    await page.evaluate(() => {
      window.TermdeckApp = class {};
      window.STAT_HISTORY_MAX = 10;
      window.THEME_DEFINITIONS = [{label: "Night", id: "dark"}, {label: "Day", id: "light"}];
      window.THEME_BY_ID = Object.fromEntries(THEME_DEFINITIONS.map(theme => [theme.id, theme]));
      window.fetch = async () => ({ok: true, json: async () => ({app: {cpu: 7, rss_kb: 256}, sessions: {}})});
    });
    for (const js of ["app_misc_ui.js", "app_settings_ui.js", "at_settings.js"]) {
      await page.addScriptTag({path: path.join(assets, js)});
    }
    await page.evaluate(async () => {
      window.calls = [];
      window.stats = document.getElementById("bottombar-stats");
      const app = Object.assign(new TermdeckApp(), {
        $: id => document.getElementById(id), projectSlug: "one", runningVersion: "fixture", agentoonDesktop: true,
        statHistory: [], settings: {show_stats: true, theme: "dark"},
        themeDefinition() { return THEME_BY_ID[this.settings.theme]; },
        buildRemoteAccessRow: () => document.createDocumentFragment(), buildLanAccessRow: () => document.createDocumentFragment(),
        buildTerminalIconSettingsRow: () => document.createDocumentFragment(), diagnosticsRecording: () => false,
        standardTallWebglEnabled: () => false, touchMobileLayoutEnabled: () => false,
        updateEventlyDemoFeatureBanner() {}, saveSettings() {}, addContextItem() {}, positionContextMenu() {},
        formatKb: size => size + "kb",
        applySettings() {
          document.body.classList.toggle("theme-light", this.settings.theme === "light");
          for (const id of ["stat-text", "stat-spark"]) this.$(id).classList.toggle("hidden", !this.settings.show_stats);
        },
        async loadProjects() { sessionStorage.setItem("projects", "loaded"); },
      });
      stats.onclick = () => app.toggleStatsMaintenanceMenu(stats);
      app.$("settings-gear").onclick = event => {
        const pop = app.$("settings-popover");
        if (pop.classList.contains("hidden")) app.openSettingsPopover(event.currentTarget);
        else pop.classList.add("hidden");
      };
      window.promptFiles = {coordinate: {revision: "p1", content: "Coordinate", custom: false},
        code: {revision: "p2", content: "Code", custom: false}};
      window.AT = {project: "one", app,
        async refresh() { calls.push(["refresh"]); dispatchEvent(new Event("at:data")); },
        async api(route, options) {
          const body = options?.body;
          calls.push([route, body]);
          if (route.startsWith("settings/prompts?section=")) {
            const section = new URLSearchParams(route.split("?")[1]).get("section");
            return {section, sections: Object.keys(promptFiles), default: section, ...promptFiles[section]};
          }
          if (route === "settings/prompts") {
            const current = promptFiles[body.section];
            if (current.revision !== body.revision) throw new Error("Instruction changed");
            Object.assign(current, {revision: current.revision + "-saved", content: body.content, custom: true});
            return {section: body.section, sections: Object.keys(promptFiles), default: body.section, ...current};
          }
          if (route.startsWith("settings/folders?")) return {folders: ["src", "wide".repeat(30)]};
          if (route === "settings/domain") return {domain: "src/" + body.leaf};
          if (route === "settings/choose") return window.choice || {cancelled: true};
          if (route === "settings/project") return {name: "different slug-2"};
          throw new Error(route);
        },
      };
      dispatchEvent(new Event("at:ready"));
      dispatchEvent(new Event("at:data"));
      await app.pollStats();
    });
  }

  async settings(page) {
    const panel = page.locator("#at-settings-panel");
    const gear = page.locator("#settings-gear");
    const pop = page.locator("#settings-popover");
    assert.equal(await page.locator("#at-settings").count(), 0);
    await gear.press("Enter");
    assert.equal(await pop.isVisible(), true);
    assert.equal(await panel.isVisible(), false);
    assert.equal(await page.locator("#bottombar-stats").isVisible(), false);
    await pop.locator(".settings-row").filter({hasText: "Resource monitor"}).getByRole("button").click();
    await page.waitForFunction(() => document.querySelector(".stats-maintenance-readout")?.textContent.includes("7%"));
    assert.equal(await page.evaluate(() => AT.app.statsMaintenanceMenuOpen()), true);
    assert.deepEqual(await page.locator(".stats-maintenance-metrics .stat-metric").allTextContents(), ["CPU— 7%", "Memory— 256kb"]);
    const graph = page.locator(".stats-maintenance-spark");
    assert.equal(await graph.isVisible(), true);
    assert.equal(await graph.evaluate(canvas =>
      canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data.some((value, index) => index % 4 === 3 && value > 0)), true);
    await page.evaluate(() => document.getElementById("context-menu").classList.add("hidden"));
    await gear.press("Enter");
    await page.locator(".settings-theme-toggle").click();
    await page.locator(".settings-theme-list").selectOption("light");
    assert.equal(await page.evaluate(() => AT.app.settings.theme), "light");
    assert.equal(await pop.getByRole("button", {name: "Project settings", exact: true}).count(), 0);
    assert.equal(await page.evaluate(() => calls.some(([route]) => route === "settings")), false);
    await pop.getByRole("button", {name: "Project prompts", exact: true}).click();
    const prompt = panel.getByLabel("Project instruction text");
    await panel.getByText("Bundled", {exact: true}).waitFor();
    assert.equal(await panel.locator("[data-project-context]").textContent(), "one");
    await prompt.fill("Unsaved coordinate draft");
    await page.evaluate(() => { AT.project = AT.app.projectSlug = "two"; dispatchEvent(new Event("at:data")); });
    await gear.click();
    await pop.getByRole("button", {name: "Project prompts", exact: true}).click();
    assert.equal(await panel.locator("[data-project-context]").textContent(), "two");
    await panel.getByText("Bundled", {exact: true}).waitFor();
    assert.equal(await prompt.inputValue(), "Coordinate");
    await page.evaluate(() => { AT.project = AT.app.projectSlug = "one"; dispatchEvent(new Event("at:data")); });
    await gear.click();
    await pop.getByRole("button", {name: "Project prompts", exact: true}).click();
    await panel.getByText("Unsaved instruction restored.").waitFor();
    assert.equal(await prompt.inputValue(), "Unsaved coordinate draft");
    await panel.locator("[data-section]").selectOption("code");
    assert.equal(await prompt.inputValue(), "Code");
    await panel.locator("[data-section]").selectOption("coordinate");
    assert.equal(await prompt.inputValue(), "Unsaved coordinate draft");
    await panel.locator("[data-menu]").click();
    assert.equal(await pop.isVisible(), true);
    await pop.getByRole("button", {name: "Project prompts", exact: true}).click();
    await panel.getByText("Unsaved instruction restored.").waitFor();
    assert.equal(await prompt.inputValue(), "Unsaved coordinate draft");
    await panel.locator("[data-save]").click();
    assert.deepEqual(await page.evaluate(() => calls.at(-1)), ["settings/prompts", {section: "coordinate", revision: "p1", content: "Unsaved coordinate draft"}]);
    await panel.getByText("Project instruction saved.").waitFor();
    await prompt.fill("Draft after save");
    await panel.locator("[data-menu]").click();
    await page.evaluate(() => Object.assign(promptFiles.coordinate, {revision: "remote", content: "Remote instruction"}));
    await pop.getByRole("button", {name: "Project prompts", exact: true}).click();
    await panel.getByText(/Draft restored. The saved instruction changed/).waitFor();
    await panel.locator("[data-save]").click();
    await panel.getByText("Instruction changed", {exact: true}).waitFor();
    assert.equal(await prompt.inputValue(), "Draft after save");
    await panel.locator("[data-discard]").click();
    assert.equal(await prompt.inputValue(), "Remote instruction");
    await page.mouse.click(1150, 60);
    assert.equal(await panel.isVisible(), false);
  }

  async peerStyles(page) {
    await page.evaluate(() => {
      document.documentElement.style.setProperty("--system-font-size", "19px");
      document.body.insertAdjacentHTML("beforeend", `
        <div id="peers">
          <button class="at-primary">Save</button>
          <form class="at-ticket-form"><button class="at-ticket-primary">Create</button><button>Cancel</button></form>
          <section id="at-questions-dialog"><button type="submit">Answer</button><button>Close</button></section>
          <section class="at-usage-dialog"><div class="at-usage-content">Usage</div></section>
        </div>`);
    });
    const actions = ["#peers .at-primary", ".at-ticket-primary", "#at-questions-dialog button[type=submit]"];
    for (const light of [false, true]) {
      await page.evaluate(light => {
        document.body.classList.toggle("theme-light", light);
        document.documentElement.style.setProperty("--accent", light ? "#0969da" : "#5ccfe6");
        document.documentElement.style.setProperty("--bg", light ? "#f2f4f7" : "#0b0e12");
      }, light);
      const styles = await page.evaluate(selectors => selectors.map(selector => {
        const css = getComputedStyle(document.querySelector(selector));
        return [css.backgroundImage, css.borderRadius, css.color];
      }), actions);
      assert.match(styles[0][0], /^linear-gradient/);
      assert.equal(styles[0][1], "8px");
      assert.equal(styles[0][2], light ? "rgb(255, 255, 255)" : "rgb(11, 14, 18)");
      assert.deepEqual(styles[1], styles[0]);
      assert.deepEqual(styles[2], styles[0]);
      for (const selector of actions) {
        const button = page.locator(selector);
        await button.hover();
        assert.equal(await button.evaluate(b => getComputedStyle(b).filter), "brightness(1.08)");
        await page.keyboard.press("Tab");
        await button.focus();
        assert.equal(await button.evaluate(b => getComputedStyle(b).outlineWidth), "2px");
      }
    }
    for (const selector of ["#at-questions-dialog", ".at-usage-dialog", ".at-usage-content"]) {
      const css = await page.locator(selector).evaluate(node => {
        const style = getComputedStyle(node);
        return [style.fontSize, style.scrollbarColor];
      });
      assert.equal(css[0], "19px");
      assert.notEqual(css[1], "auto");
    }
    assert.deepEqual(await page.locator("#peers button:last-child").evaluateAll(buttons =>
      buttons.map(b => getComputedStyle(b).backgroundImage)), ["none", "none"]);
    await page.locator("#peers").evaluate(node => node.remove());
  }

  async folders(page) {
    const panel = page.locator("#at-settings-panel");
    await page.setViewportSize({width: 320, height: 510});
    await page.evaluate(() => AT.settings.add("domain"));
    await panel.getByText("src/").click();
    await panel.locator("select").selectOption("new");
    await panel.locator("input").fill("new child");
    assert.equal(await panel.evaluate(p => p.scrollWidth <= p.clientWidth), true);
    await panel.locator(".at-primary").evaluate(b => { b.click(); b.click(); });
    assert.deepEqual(await page.evaluate(() => calls.slice(-2)), [
      ["settings/domain", {path: "src", leaf: "new child"}], ["refresh"],
    ]);
    assert.equal(await page.evaluate(() => calls.filter(([name]) => name === "settings/domain").length), 1);
    await page.evaluate(() => AT.settings.add("project"));
    await panel.locator("[data-choose]").click();
    assert.equal(await panel.locator(".at-primary").isDisabled(), true);
    await page.evaluate(() => { window.choice = new Promise(resolve => { window.resolve = resolve; }); });
    await panel.locator("[data-choose]").click();
    await page.keyboard.press("Escape");
    await page.evaluate(() => resolve({directory: "/old", token: "stale"}));
    assert.equal(await panel.isVisible(), false);
    await page.evaluate(() => {
      window.choice = {directory: "/parent", token: "token", configured: false};
      AT.settings.add("project");
    });
    await panel.locator("select").selectOption("new");
    await panel.locator("[data-choose]").click();
    await panel.locator("input").fill("sample");
    assert.equal(await page.evaluate(() => calls.some(call => call[0] === "settings/project")), false);
    await panel.getByRole("button", {name: "Initialize & add"}).click();
    await page.waitForURL("http://fixture.invalid/p/different%20slug-2");
    assert.equal(await page.evaluate(() => sessionStorage.getItem("projects")), "loaded");
  }

  async run() {
    const browser = await chromium.launch();
    try {
      const drawer = new DrawerFixture();
      for (const width of [375, 390, 1280]) await drawer.check(browser, width);
      await drawer.check(browser, 375, 300);
      const page = await browser.newPage();
      page.setDefaultTimeout(3500);
      const errors = [];
      page.on("pageerror", error => { console.error(error.message); errors.push(error.message); });
      await this.install(page);
      await this.settings(page);
      await this.peerStyles(page);
      await this.folders(page);
      assert.deepEqual(errors, []);
      console.log("Desktop settings browser fixtures passed");
    } finally {
      await browser.close();
    }
  }
}

if (require.main === module) new SettingsFixture().run().catch(error => { console.error(error); process.exitCode = 1; });
