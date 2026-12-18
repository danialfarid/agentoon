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
      settings: {directory: "/fixture/.agentoon", location: "project", revision: "v1", settings: {version: 1, text_size: 15}},
      questions: {questions: []},
    };
    await page.route("**/*", route => {
      const request = route.request(), {pathname} = new URL(request.url());
      if (request.method() !== "GET") return route.abort();
      if (pathname === "/p/fixture") return route.fulfill({contentType: "text/html", body: html});
      if (pathname.startsWith("/filebrowser/static/")) {
        return route.fulfill({path: path.join(__dirname, "..", pathname)});
      }
      if (pathname.startsWith("/static/")) return route.fulfill({path: path.join(assets, pathname.slice(8))});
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
            this.applySettings({fitTerminals: false});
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
    const navigation = ["#project-select", "#at-domain-row .at-dropdown", "#at-tools input", "#at-tools [aria-label='New request']",
      "#at-insights button", "#at-tools [aria-label='Active only']",
      "#view-terminals", "#view-project", "#view-search", "#view-git", "#keys-btn", "#settings-gear", "#at-settings button",
      "[aria-label='Add project or domain']"];
    if (mobile) navigation.push("#mobile-sidebar-pin", "#mobile-sidebar-collapse");
    await this.reachable(page, navigation);
    if (mobile) {
      await page.locator("[aria-label='Add project or domain']").tap();
      await page.locator(".at-sidebar-popup [aria-label='Project']").tap();
      await page.locator("#at-settings-panel [data-choose]").waitFor();
      await page.locator("#at-settings-panel [data-cancel]").tap();
      await page.locator("#at-settings button").tap();
      await page.locator("#at-settings-panel [data-save]").waitFor();
      await page.locator("#at-settings-panel header button").tap();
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
      <div id="at-settings"></div><button id="settings-gear" style="position:fixed; bottom:8px">Native</button>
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
      window.saved = {directory: "/root/" + "long/".repeat(30), location: "project", revision: "v1",
        settings: {version: 1, text_size: 15}};
      const app = Object.assign(new TermdeckApp(), {
        $: id => document.getElementById(id), projectSlug: "one", runningVersion: "fixture",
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
      window.AT = {project: "one", app,
        async refresh() { calls.push(["refresh"]); dispatchEvent(new Event("at:data")); },
        async api(route, options) {
          const body = options?.body;
          calls.push([route, body]);
          if (route === "settings") {
            if (window.offline) return {location: "custom", directory: "/drive/settings", recovery_revision: "offline-v1"};
            if (body) saved.settings = body.settings;
            return saved;
          }
          if (route === "settings/recover") {
            if (window.stale) throw new Error("Storage changed. Reopen settings to review it.");
            window.offline = false;
            return saved;
          }
          if (route === "settings/review") return JSON.parse(body.source);
          if (route === "settings/switch") return {...saved, location: body.location, settings: {version: 1, text_size: 16}};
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
    const gear = page.locator("#at-settings button");
    assert.equal(await gear.count(), 1);
    await gear.press("Enter");
    assert.equal(await panel.isVisible(), true);
    assert.equal(await panel.locator("#stat-text").textContent(), "— 7%— 256kb");
    await page.locator("#bottombar-stats").click();
    assert.equal(await page.evaluate(() => AT.app.statsMaintenanceMenuOpen()), true);
    await page.locator("#bottombar-stats").click();
    await panel.locator("[data-theme]").click();
    assert.equal(await panel.isVisible(), false);
    await page.locator(".settings-theme-toggle").click();
    await page.locator(".settings-theme-list").selectOption("light");
    assert.equal(await page.evaluate(() => AT.app.settings.theme), "light");
    await page.locator(".settings-row").filter({hasText: "Resource monitor"}).getByRole("button").click();
    await page.locator("#settings-popover").press("Escape");
    await gear.press("Enter");
    assert.equal(await page.locator("#bottombar-stats").isVisible(), false);
    await page.evaluate(() => { AT.app.settings.show_stats = true; AT.app.applySettings(); });
    assert.equal(await page.evaluate(() => document.querySelector("#at-settings-panel #bottombar-stats") === stats), true);
    await panel.locator("input[type=file]").setInputFiles({
      name: "settings.json", mimeType: "application/json", buffer: Buffer.from('{"version":1,"text_size":22}'),
    });
    await panel.getByText("Review import", {exact: false}).waitFor();
    assert.equal(await page.evaluate(() => saved.settings.text_size), 15);
    await panel.locator("[data-save]").click();
    assert.equal(await page.evaluate(() => getComputedStyle(AT.settings.panel).fontSize), "22px");
    const download = page.waitForEvent("download");
    await panel.locator("[data-export]").click();
    const file = await download;
    assert.equal(file.suggestedFilename(), "agentoon-settings.json");
    const text = await require("node:fs/promises").readFile(await file.path(), "utf8");
    assert.deepEqual(JSON.parse(text), {version: 1, text_size: 22});
    for (const width of [320, 375, 1200]) {
      await page.setViewportSize({width, height: 540});
      assert.equal(await panel.evaluate(p => p.scrollWidth <= p.clientWidth && p.getBoundingClientRect().right <= innerWidth), true);
    }
    await panel.locator("select").selectOption("home");
    await panel.locator("[data-switch]").click();
    assert.equal(await panel.locator("input[type=number]").inputValue(), "16");
    await page.keyboard.press("Escape");
    assert.equal(await gear.evaluate(g => g === document.activeElement), true);
    await gear.click();
    await page.mouse.click(1150, 60);
    assert.equal(await panel.isVisible(), false);
  }

  async recovery(page) {
    await page.evaluate(() => { window.offline = window.stale = true; });
    const panel = page.locator("#at-settings-panel");
    const gear = page.locator("#at-settings button");
    await gear.click();
    assert.match(await panel.locator("[role=status]").innerText(), /unavailable.*\/drive\/settings/);
    assert.equal(await panel.locator("[data-save]").isVisible(), false);
    assert.equal(await page.evaluate(() => calls.some(([route]) => route === "settings/recover")), false);
    const recover = panel.getByRole("button", {name: "Return to project storage"});
    await recover.click();
    assert.match(await panel.locator("[role=status]").innerText(), /Storage changed/);
    await page.keyboard.press("Escape");
    await page.evaluate(() => { window.stale = false; });
    await gear.click();
    await recover.click();
    assert.deepEqual(await page.evaluate(() => calls.at(-1)), ["settings/recover", {recovery_revision: "offline-v1"}]);
    assert.equal(await recover.isVisible(), false);
    assert.equal(await panel.locator("select").inputValue(), "project");
    assert.equal(await panel.locator("input[type=number]").inputValue(), "22");
    assert.equal(await panel.locator("[data-save]").isVisible(), true);
    await page.keyboard.press("Escape");
  }

  async peerStyles(page) {
    await page.evaluate(() => {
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
      assert.equal(css[0], "22px");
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
      await this.recovery(page);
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
