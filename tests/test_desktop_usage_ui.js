const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const assets = path.join(__dirname, "..", "termdeck", "static");
const read = name => fs.readFileSync(path.join(assets, name), "utf8");
const lightTheme = {
  "--bg": "#f3f4f6", "--panel": "#f6f7f8", "--panel2": "#e6e9ee", "--border": "#c5ceda",
  "--text": "#192635", "--dim": "#505e70", "--accent": "#176791", "--active-border": "#5685a0",
  "--active-bg": "#d6e6f0", "--term-bg": "#fbfcfe", "--term-text": "#293849", "--term-blue": "#235398",
};

class InsightsFixture {
  constructor(page, width, theme) {
    this.page = page;
    this.mobile = width < 900;
    this.width = width;
    this.theme = theme;
    this.meters = page.locator("#at-usage-meters");
    this.native = page.locator("#status-usage");
    this.toggle = page.getByRole("button", {name: "Conversation", exact: true});
    this.conversation = page.getByRole("region", {name: "Request conversation"});
    this.usage = page.locator("#at-task-usage");
    this.longUsage = this.usage.locator(".at-usage-long");
    this.shortUsage = this.usage.locator(".at-usage-short");
    this.insights = page.locator("#at-insights").getByRole("button", {name: "Insights"});
    this.dialog = page.getByRole("dialog");
  }

  async install() {
    await this.page.setContent(`
      <aside id="sidebar">
        <div id="project-header-row"></div>
        <button id="view-terminals" aria-selected="true">Terminals</button>
        <button id="view-project" aria-selected="false">Files</button>
        <button id="view-git" aria-selected="false">Git</button>
        <button id="outside">Outside</button>
      </aside>
      <div id="main">
        <div id="editor-area" class="hidden"><button id="editor-action">Edit file</button></div>
        <div id="git-review-area" class="hidden"><button id="git-action">Git diff</button></div>
        <div id="file-history-diff-pane" class="hidden"></div>
        <div id="history-area" class="transcript-first">
          <div id="history-body" tabindex="0"></div>
          <div id="history-composer"><textarea id="history-prompt"></textarea></div>
        </div>
        <div id="terminal-area" class="history-suspended"><textarea id="terminal-input"></textarea></div>
        <div id="already-inert" hidden inert></div>
      </div>
      <div id="settings-fixture" hidden></div>
    `);
    await this.page.evaluate(({nativeHTML, mobile, palette}) => {
      const original = new DOMParser().parseFromString(nativeHTML, "text/html");
      const popIn = (id, target) => target.append(original.getElementById(id));
      popIn("bottombar", document.getElementById("main"));
      popIn("mobile-sidebar-toggle", document.body);
      popIn("mobile-history-controls", document.body);
      document.documentElement.setAttribute("data-agentoon-desktop", "");
      if (palette) {
        document.body.classList.add("theme-light");
        for (const [key, value] of Object.entries(palette)) document.body.style.setProperty(key, value);
      }
      if (mobile) document.body.classList.add("mobile-touch-layout", "mobile-sidebar-collapsed", "mobile-history-surface");
      const byId = id => document.getElementById(id);
      byId("history-btn").className = mobile ? "hidden" : "on";
      byId("history-btn").setAttribute("aria-label", "Open terminal");
      byId("history-btn").querySelector(".codicon").className = "codicon codicon-terminal";
      byId("history-scroll-bottom").classList.remove("hidden");
      const native = byId("status-usage");
      native.classList.remove("hidden");
      native.title = "Native";
      native.textContent = "12% native";
      native.dataset.original = "unchanged";
      window.originals = Object.fromEntries([
        "main", "history-area", "history-body", "history-composer", "history-prompt", "terminal-area",
        "terminal-input", "status-usage", "bottombar-stats", "mobile-history-controls", "history-scroll-bottom",
        "scroll-bottom-btn", "history-btn", "already-inert",
      ].map(id => [id, byId(id)]));
      byId("history-prompt").value = "Unsent coordinator draft";
      byId("terminal-input").value = "Retained terminal buffer";
      for (let index = 0; index < 100; index++) {
        const row = document.createElement("p");
        row.textContent = `Native transcript row ${index}`;
        row.style.lineHeight = "24px";
        byId("history-body").append(row);
      }
      window.nativeActions = [];
      const open = (id, action) => byId(id).addEventListener("click", () => {
        nativeActions.push(id);
        action?.();
      });
      window.showTerminal = () => {
        byId("history-area").classList.add("hidden");
        byId("terminal-area").classList.remove("history-suspended");
        byId("terminal-input").focus({preventScroll: true});
      };
      window.showTranscript = () => {
        byId("history-area").classList.remove("hidden");
        byId("terminal-area").classList.add("history-suspended");
      };
      open("history-btn", showTerminal);
      open("view-project", () => byId("view-project").setAttribute("aria-selected", "true"));
      open("view-git", () => byId("view-git").setAttribute("aria-selected", "true"));
      open("history-scroll-bottom");
      open("scroll-bottom-btn");
      open("mobile-display-larger");
      open("mobile-display-smaller");
      open("mobile-history-filter-toggle", () => byId("history-body").focus());
      window.AT = {
        app: {
          projectSlug: "sandbox", activeFileKey: null,
          eventToBinding: event => event.altKey ? `Alt+${event.key}` : "",
          bindingMap: () => ({"Alt+g": "toggle-history"}),
        },
        project: "sandbox", selected: "north/tasks/a",
      };
      document.addEventListener("keydown", event => {
        if (AT.app.eventToBinding(event) === "Alt+g") {
          nativeActions.push("shortcut");
          showTerminal();
        }
        if (event.key === "Escape") nativeActions.push("outside-escape");
      });
      window.meterEvents = [];
      window.addEventListener("at:meters", ({detail}) => meterEvents.push({
        node: detail, valid: detail.id === "at-usage-meters" && detail.isConnected,
        position: detail.parentNode.lastElementChild === detail,
        native: detail.contains(originals["status-usage"]),
      }));
      window.requests = [];
      window.pending = [];
      window.hiddenFixture = false;
      window.clock = 0;
      window.conversationVersion = 0;
      Date.now = () => window.clock;
      Object.defineProperty(document, "hidden", {get: () => window.hiddenFixture});
      window.setInterval = callback => { window.poll = callback; return 1; };
      window.tick = () => { window.clock += 5000; window.poll(); };
      window.emit = event => dispatchEvent(new Event("at:" + event));
      window.selectTask = task => { AT.selected = task; emit("select"); };
      window.fetch = (url, options) => new Promise(resolve => {
        const parsed = new URL(url, "https://fixture.invalid");
        const type = parsed.pathname.split("/").at(-1);
        const request = {type, ...Object.fromEntries(parsed.searchParams), signal: options.signal};
        window.requests.push(request);
        const respond = () => {
          const name = request.task?.split("/").at(-1);
          const tokens = name === "unknown-tokens" ? null : name === "wide-usage" ? (request.descendants === "true"
            ? 500000000 : 480000000) : name === "zero" ? 0 : request.project === "next" ? 4000
            : name === "b" ? 800 : request.descendants === "true" ? 2100 : 1500;
          const cachePercent = name === "unknown-cache" ? null : name === "wide-usage" || name === "unknown-tokens"
            ? 95 : tokens === 0 ? 0 : 45.14285;
          const model = {provider: "codex", model: request.task || request.project, events: 3,
                         cache_events: 2, total_tokens: tokens, input_tokens: Math.max(0, tokens - 200),
                         output_tokens: tokens ? 200 : 0, cache_read_tokens: tokens ? 500 : 0,
                         cache_creation_tokens: null, cache_percent: cachePercent};
          const usage = {coverage: "partial", issues: ["unavailable_terminal_binding"],
                         totals: model, models: [model], threads: 2, threads_with_usage: 1};
          const entries = request.task?.endsWith("/empty") ? [] : Array.from({length: 40}, (_, index) => ({
            speaker: index % 2 ? "Codex" : "You", kind: index % 2 ? "assistant" : "user",
            text: index === 0 ? '<img src=x onerror="window.injected=true"> literal' : `${request.task} message ${index}`,
            at: "2026-01-01T00:00:00+00:00",
          }));
          if (conversationVersion && entries.length) entries.unshift({speaker: "Question #1", kind: "question", text: `Live message ${conversationVersion}`,
                                                                at: "2026-01-02T00:00:00+00:00"});
          const payload = type === "usage" ? usage : type === "insights"
            ? {usage, tickets: {in_progress: 2, done: 1}, managed_runs: {code: 4}} : {entries};
          resolve({ok: !request.task?.endsWith("/error"), json: async () => payload});
        };
        if (window.delay?.(request)) window.pending.push({request, respond});
        else respond();
      });
    }, {nativeHTML: read("index.html"), mobile: this.mobile, palette: this.theme === "light" ? lightTheme : null});
    const font = fs.readFileSync(path.join(assets, "vendor/codicons/codicon.ttf")).toString("base64");
    const icons = read("vendor/codicons/codicon.css").replace(/url\([^)]*codicon\.ttf[^)]*\)/, `url(data:font/ttf;base64,${font})`);
    const styles = ["style.css", "at_core.css", "at_tickets.css", "at_usage.css", "at_questions.css"].map(read);
    await this.page.addStyleTag({content: styles.join("\n") + icons});
    await this.page.addScriptTag({content: read("at_usage.js")});
    await this.usage.getByText(this.mobile ? "1.5K · 45.1%" : "1.5K request tokens · 45.1% cache",
                               {exact: true}).waitFor();
  }

  async checkMount() {
    await this.page.evaluate(() => { emit("data"); emit("select"); });
    assert.equal(await this.page.evaluate(() => requests.length), 1);
    assert.equal(await this.native.textContent(), "12% native");
    assert.equal(await this.native.getAttribute("title"), "Native");
    assert.equal(await this.native.getAttribute("data-original"), "unchanged");
    assert.equal(await this.meters.locator("#status-usage").count(), 1);
    assert.equal(await this.toggle.getAttribute("aria-controls"), "at-conversation");
    assert.equal(await this.toggle.getAttribute("aria-pressed"), "false");
    assert.equal(await this.toggle.textContent(), "");
    const look = await this.page.evaluate(() => {
      const resize = id => getComputedStyle(document.getElementById(id));
      const toggle = document.getElementById("at-conversation-toggle");
      const bar = document.getElementById("bottombar");
      const meter = document.getElementById("at-usage-meters");
      return {
        beside: toggle.previousElementSibling.id === "history-btn",
        font: resize("at-task-usage").fontFamily === resize("status-usage").fontFamily &&
          resize("at-task-usage").fontSize === resize("status-usage").fontSize,
        nativeSize: resize("at-conversation-toggle").minWidth === resize("history-btn").minWidth &&
          resize("at-conversation-toggle").height === resize("history-btn").height &&
          getComputedStyle(toggle.firstElementChild).fontSize === resize("history-btn").fontSize,
        nativeRules: resize("history-btn").display !== "none",
        last: bar.lastElementChild === meter && !!(bar.querySelector(".footer-spacer").compareDocumentPosition(meter)
          & Node.DOCUMENT_POSITION_FOLLOWING),
        overflow: resize("bottombar").overflowX === "auto" && bar.scrollWidth > bar.clientWidth,
        statsUntouched: bar.contains(originals["bottombar-stats"]),
      };
    });
    assert.deepEqual(look, {beside: true, font: true, nativeSize: true, nativeRules: !this.mobile, last: true,
                            overflow: this.mobile, statsUntouched: true});
    assert.equal(await this.page.getByRole("button", {name: "Insights"}).count(), 0);
    await this.page.evaluate(() => {
      const mount = document.createElement("div");
      mount.id = "at-insights";
      document.getElementById("project-header-row").append(mount);
      const bell = document.createElement("button");
      bell.id = "at-questions-bell";
      bell.className = "at-has-questions";
      bell.setAttribute("aria-label", "Questions, 12 unanswered");
      const icon = document.createElement("span");
      icon.className = "codicon codicon-bell";
      icon.setAttribute("aria-hidden", "true");
      const count = document.createElement("span");
      count.className = "at-questions-count";
      count.setAttribute("aria-hidden", "true");
      count.textContent = "12";
      bell.append(icon, count);
      meterEvents[0].node.before(bell);
      document.getElementById("settings-fixture").append(originals["bottombar-stats"]);
      emit("data");
      tick();
    });
    assert.equal(await this.insights.count(), this.mobile ? 0 : 1);
    assert.equal(await this.page.evaluate(() => meterEvents.length), 1);
    assert.deepEqual(await this.page.evaluate(() => ({
      bell: meterEvents[0].node.previousElementSibling.id,
      valid: meterEvents[0].valid && meterEvents[0].position && meterEvents[0].native,
      stats: originals["bottombar-stats"].parentNode.id,
    })), {bell: "at-questions-bell", valid: true, stats: "settings-fixture"});
  }

  async fitLayout() {
    return this.page.evaluate(() => {
      const bar = document.getElementById("bottombar");
      const meter = document.getElementById("at-usage-meters");
      const conversation = document.getElementById("at-conversation-toggle");
      const bell = document.getElementById("at-questions-bell");
      const context = originals["status-usage"];
      const usage = document.getElementById("at-task-usage");
      const activeLabel = [...usage.children].find(node => node.getClientRects().length);
      const bounds = bar.getBoundingClientRect();
      const span = (element, text = false) => {
        const range = document.createRange();
        range.selectNodeContents(element);
        const rect = text ? range.getBoundingClientRect() : element.getBoundingClientRect();
        return [rect.left - bounds.left, rect.right - bounds.left].map(num => Math.round(num * 10) / 10);
      };
      const controls = [...bar.querySelectorAll(":scope > button")].filter(node => node !== bell && node.getClientRects().length);
      return {
        viewport: window.innerWidth, pane: originals.main.clientWidth, width: bar.clientWidth, scroll: bar.scrollWidth,
        context: span(context, true), usage: span(activeLabel, true), bell: span(bell),
        count: span(bell.querySelector(".at-questions-count"), true),
        label: activeLabel.textContent,
        controls: controls.map(node => ({
          id: node.id || node.className, width: node.offsetWidth, height: node.offsetHeight, bounds: span(node),
        })),
        unchanged: context === document.getElementById("status-usage") && context.parentNode === meter &&
          context.title === "Native" && context.textContent === "ctx 177k/272k",
        order: meter === bar.lastElementChild && bell.nextElementSibling === meter &&
          bar.querySelector(".footer-spacer").nextElementSibling === bell &&
          conversation.previousElementSibling.id === "history-btn" && !bar.contains(originals["bottombar-stats"]),
        focusable: usage.tabIndex === 0,
        gap: getComputedStyle(bar).columnGap,
      };
    });
  }

  async checkFit() {
    await this.page.evaluate(mobile => {
      const byId = id => document.getElementById(id);
      const bar = byId("bottombar");
      const description = document.createElement("button");
      description.className = "at-ticket-description-toggle";
      description.setAttribute("aria-label", "Task description");
      const icon = document.createElement("span");
      icon.className = "codicon codicon-note";
      description.append(icon);
      bar.querySelector(".footer-spacer").before(description);
      window.fitDescription = description;
      window.fitVisibility = new Map();
      const controls = [
        "terminal-resync-btn", "history-scroll-bottom", "reveal-session-btn",
        mobile ? "attach-btn" : "history-btn", "at-conversation-toggle", "at-questions-bell",
      ];
      for (const button of bar.querySelectorAll(":scope > button[id]")) {
        fitVisibility.set(button, button.className);
        button.classList.toggle("hidden", !controls.includes(button.id));
      }
      originals["status-usage"].textContent = "ctx 177k/272k";
      byId("status-name").textContent = "Native status text";
      byId("history-meta").textContent = "Codex · gpt-6.3-astra · high";
      byId("history-meta").classList.remove("hidden");
      byId("terminal-age").textContent = "3h 14m";
      byId("terminal-age").classList.remove("hidden");
      selectTask("north/tasks/wide-usage");
    }, this.mobile);
    const label = "Request usage details: 480,000,000 observed tokens; cache hit rate 95%; partial coverage.";
    const button = this.page.getByRole("button", {name: label, exact: true});
    await button.waitFor();
    assert.equal(await button.getAttribute("title"), label);
    const wide = this.mobile ? null : await this.fitLayout();
    if (wide) {
      assert.equal(wide.label, "480M request tokens · 95% cache");
      assert.equal(wide.gap, "9px");
      assert.equal(wide.width, wide.scroll);
      await this.page.evaluate(() => {
        document.getElementById("sidebar").style.flexBasis = "1010px";
      });
    }
    await this.shortUsage.waitFor();
    assert.equal(await this.longUsage.isHidden(), true);
    const tight = await this.fitLayout();
    assert.equal(tight.viewport, this.width);
    assert.equal(tight.pane, this.mobile ? this.width : 430);
    assert.equal(tight.width, tight.pane);
    assert.equal(tight.scroll, tight.width, JSON.stringify(tight));
    assert.equal(tight.label, "480M · 95%");
    assert.equal(tight.unchanged && tight.order && tight.focusable, true);
    assert.equal(tight.controls.length, 6);
    assert.ok(tight.controls.every(control => control.width >= 26 && control.height >= 23 &&
      control.bounds[0] >= 0 && control.bounds[1] <= tight.width));
    assert.ok(tight.bell[0] >= 0 && tight.bell[0] < tight.count[0] && tight.count[0] < tight.count[1] &&
      tight.count[1] < tight.context[0] && tight.bell[1] < tight.context[0] &&
      tight.context[1] <= tight.usage[0] && tight.usage[1] <= tight.width);
    assert.equal(await button.getAttribute("aria-label"), label);
    assert.equal(await button.getAttribute("title"), label);
    await button.focus();
    await this.page.keyboard.press("Enter");
    await this.dialog.getByText("480,000,000", {exact: true}).first().waitFor();
    await this.dialog.getByLabel("Include all child requests").check();
    await this.dialog.getByText("500,000,000", {exact: true}).first().waitFor();
    await this.page.keyboard.press("Escape");
    await this.dialog.waitFor({state: "hidden"});
    await this.page.evaluate(() => selectTask("north/tasks/unknown-tokens"));
    await this.shortUsage.filter({hasText: /^— · 95%$/}).waitFor();
    assert.match(await this.usage.getAttribute("title"), /observed tokens unavailable; cache hit rate 95%/);
    await this.page.evaluate(() => selectTask("north/tasks/unknown-cache"));
    await this.shortUsage.filter({hasText: /^1\.5K · —$/}).waitFor();
    assert.match(await this.usage.getAttribute("title"), /1,500 observed tokens; cache hit rate unavailable/);
    await this.page.evaluate(() => selectTask("north/tasks/wide-usage"));
    await button.waitFor();

    assert.equal(await this.page.evaluate(() => {
      const vars = {"--ui-scale": "1.4", "--bottom-font-size": "19px", "--ui-font-size": "14px"};
      for (const [key, value] of Object.entries(vars)) document.body.style.setProperty(key, value);
      const bar = document.getElementById("bottombar");
      const right = document.getElementById("at-task-usage");
      bar.scrollLeft = bar.scrollWidth;
      const fallback = bar.scrollWidth > bar.clientWidth && bar.scrollLeft > 0 &&
        right.getBoundingClientRect().right <= bar.getBoundingClientRect().right;
      for (const key of Object.keys(vars)) document.body.style.removeProperty(key);
      bar.scrollLeft = 0;
      return fallback;
    }), true);

    if (wide) {
      const wideSizes = wide.controls.map(({id, width, height}) => ({id, width, height}));
      assert.deepEqual(tight.controls.map(({id, width, height}) => ({id, width, height})), wideSizes);
      await this.page.evaluate(() => {
        document.getElementById("sidebar").style.flexBasis = "";
      });
      await this.longUsage.waitFor();
      assert.deepEqual(await this.fitLayout(), wide);
      assert.equal(await button.getAttribute("title"), label);
    }
    process.stdout.write(`Bar ${this.theme}: viewport ${tight.viewport}px, pane ${tight.pane}px, ` +
      `client/scroll ${tight.width}/${tight.scroll}px, bell ${tight.bell.join("–")}, ` +
      `ctx ${tight.context.join("–")}, usage ${tight.usage.join("–")}px` +
      (wide ? `; restored pane ${wide.pane}px` : "") + "\n");
    await this.page.evaluate(() => {
      for (const [button, classes] of fitVisibility) button.className = classes;
      fitDescription.remove();
      originals["status-usage"].textContent = "12% native";
      for (const id of ["status-name", "history-meta", "terminal-age"]) {
        const element = document.getElementById(id);
        element.textContent = "";
        if (id !== "status-name") element.classList.add("hidden");
      }
      selectTask("north/tasks/a");
    });
  }

  async checkConversation() {
    const draft = this.page.locator("#history-prompt");
    await draft.focus();
    await this.page.locator("#history-body").evaluate(node => { node.scrollTop = 143; });
    await this.toggle.click();
    await this.conversation.getByText("north/tasks/a message 39", {exact: true}).waitFor();
    assert.equal(await this.dialog.count(), 0);
    assert.equal(await this.toggle.getAttribute("aria-pressed"), "true");
    assert.match(await this.toggle.getAttribute("class"), /\bon\b/);
    assert.equal(await this.conversation.getByRole("listitem").count(), 40);
    assert.equal(await this.conversation.locator("img").count(), 0);
    assert.match(await this.conversation.textContent(), /<img src=x/);
    assert.equal(await this.page.evaluate(() => window.injected ?? false), false);
    assert.equal(await this.conversation.locator("time").first().getAttribute("datetime"), "2026-01-01T00:00:00+00:00");
    assert.deepEqual(await this.conversation.evaluate(node => {
      // The conversation covers the transcript and ends above the prompt, which stays usable (Q3).
      const composer = originals["history-composer"].getBoundingClientRect();
      const rect = node.getBoundingClientRect(), main = originals.main.getBoundingClientRect();
      const style = getComputedStyle(node), nativePart = getComputedStyle(originals["history-area"]);
      originals["history-body"].focus();
      const bodyFocused = document.activeElement === originals["history-body"];
      originals["history-prompt"].focus();
      return {
        fit: rect.top === main.top && rect.width === main.width && Math.abs(rect.bottom - composer.top) < 1,
        theme: style.backgroundColor === nativePart.backgroundColor && style.color === nativePart.color,
        padding: parseInt(style.paddingTop, 10),
        transcriptProtected: !bodyFocused,
        promptUsable: document.activeElement === originals["history-prompt"],
        pointerProtected: node.contains(document.elementFromPoint(rect.left + 30, rect.bottom - 20)),
        scrollable: node.scrollHeight > node.clientHeight,
        covered: ["history-body", "terminal-area", "already-inert"].every(id => originals[id].inert) &&
          !originals["history-composer"].inert && !originals["history-area"].inert,
      };
    }), {fit: true, theme: true, padding: this.mobile ? 56 : 10, transcriptProtected: true, promptUsable: true,
         pointerProtected: true, scrollable: true, covered: true});
    await this.page.keyboard.press("Tab");
    assert.equal(await draft.evaluate(node => node === document.activeElement), false);
    await this.native.evaluate(node => { node.closest("#bottombar").style.minHeight = "48px"; });
    await this.page.waitForFunction(() => Math.abs(document.getElementById("at-conversation").getBoundingClientRect().bottom -
      document.getElementById("history-composer").getBoundingClientRect().top) < 1);
    await this.native.evaluate(node => { node.closest("#bottombar").style.minHeight = ""; });
    await this.conversation.focus();
    await this.conversation.evaluate(node => {
      node.scrollTop = 440;
      const row = [...node.querySelectorAll("li")].find(line => line.getBoundingClientRect().top >= node.getBoundingClientRect().top);
      window.anchor = {row, top: row.getBoundingClientRect().top};
      const text = row.lastElementChild;
      const range = document.createRange();
      range.selectNodeContents(text);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      window.selectedConversationText = window.getSelection().toString();
      window.conversationVersion++;
      tick();
    });
    await this.conversation.getByText("Live message 1", {exact: true}).waitFor();
    assert.deepEqual(await this.conversation.evaluate(node => ({
      stable: anchor.row.isConnected && Math.abs(anchor.row.getBoundingClientRect().top - anchor.top) < 1,
      selected: window.getSelection().toString() === selectedConversationText && !!selectedConversationText,
      native: originals["history-body"].scrollTop,
      local: node.scrollTop > 440,
    })), {stable: true, selected: true, native: 143, local: true});
    await this.page.locator("#history-scroll-bottom").click();
    assert.equal(await this.conversation.isVisible(), true);
    if (this.mobile) {
      await this.page.locator("#mobile-display-larger").click();
      await this.page.locator("#mobile-display-smaller").click();
      assert.equal(await this.page.evaluate(() => nativeActions.includes("mobile-display-smaller")), true);
    }
    await this.conversation.focus();
    const escapes = await this.page.evaluate(() => nativeActions.filter(action => action === "outside-escape").length);
    await this.page.keyboard.press("Escape");
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await draft.evaluate(node => node === document.activeElement), true);
    assert.equal(await this.page.evaluate(() => nativeActions.filter(action => action === "outside-escape").length),
                 escapes);
    assert.deepEqual(await this.page.evaluate(() => ({
      nodes: Object.entries(originals).every(([id, node]) => document.getElementById(id) === node),
      composer: originals["history-composer"].parentNode === originals["history-area"],
      text: originals["history-body"].firstElementChild.textContent,
      draft: originals["history-prompt"].value, scroll: originals["history-body"].scrollTop,
      terminal: originals["terminal-input"].value, terminalParent: originals["terminal-input"].parentNode.id,
      covered: originals["history-area"].inert || originals["terminal-area"].inert,
      preexisting: originals["already-inert"].inert,
    })), {nodes: true, composer: true, text: "Native transcript row 0", draft: "Unsent coordinator draft", scroll: 143,
         terminal: "Retained terminal buffer", terminalParent: "terminal-area", covered: false, preexisting: true});
    await this.toggle.focus();
    await this.page.keyboard.press("Space");
    await this.conversation.waitFor();
    await this.usage.focus();
    await this.page.keyboard.press("Escape");
    assert.equal(await this.conversation.isVisible(), true);
    assert.equal(await this.page.evaluate(() => nativeActions.at(-1)), "outside-escape");
    await this.toggle.click();
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await this.toggle.evaluate(node => node === document.activeElement), true);
    const conversationReads = await this.page.evaluate(() => requests.filter(r => r.type === "conversation").length);
    await this.page.evaluate(() => tick());
    assert.equal(await this.page.evaluate(() => requests.filter(r => r.type === "conversation").length), conversationReads);
  }

  async checkSelectionAndNavigation() {
    await this.page.evaluate(() => {
      window.delay = request => request.type === "conversation" && request.task.endsWith("/a");
    });
    await this.toggle.click();
    await this.conversation.getByText("Loading conversation…").waitFor();
    await this.page.evaluate(() => selectTask("north/tasks/b"));
    await this.conversation.getByText("north/tasks/b message 39", {exact: true}).waitFor();
    assert.ok(await this.conversation.evaluate(node => node.scrollHeight - node.clientHeight - node.scrollTop < 2));
    assert.equal(await this.page.evaluate(() => {
      const old = pending.shift();
      old.respond();
      return old.request.signal.aborted;
    }), true);
    assert.doesNotMatch(await this.conversation.textContent(), /north\/tasks\/a message/);
    await this.conversation.evaluate(node => { node.scrollTop = 395; });
    await this.page.evaluate(() => {
      originals["history-body"].lastElementChild.textContent = "native refresh";
      originals["history-area"].classList.toggle("transcript-first");
      emit("data");
    });
    assert.equal(await this.conversation.evaluate(node => node.scrollTop), 395);
    assert.equal(await this.conversation.isVisible(), true);
    await this.page.evaluate(() => selectTask("north/tasks/a"));
    await this.conversation.getByText("Loading conversation…").waitFor();
    assert.equal(await this.conversation.evaluate(node => node.scrollTop), 0);
    assert.doesNotMatch(await this.conversation.textContent(), /north\/tasks\/b message/);
    await this.page.evaluate(() => selectTask("north/tasks/empty"));
    await this.conversation.getByText("No messages yet").waitFor();
    assert.equal(await this.page.evaluate(() => {
      const old = pending.shift();
      old.respond();
      return old.request.signal.aborted;
    }), true);
    assert.equal(await this.conversation.evaluate(node => node.scrollTop), 0);
    await this.page.evaluate(() => selectTask("north/tasks/error"));
    await this.conversation.getByText("Conversation unavailable").waitFor();

    if (this.mobile) {
      await this.page.locator("#mobile-history-filter-toggle").click();
      await this.conversation.waitFor({state: "hidden"});
      assert.equal(await this.page.evaluate(() => nativeActions.at(-1)), "mobile-history-filter-toggle");
      assert.equal(await this.page.locator("#history-body").evaluate(node => node === document.activeElement), true);
      await this.toggle.click();
      await this.conversation.focus();
      await this.page.keyboard.press("Alt+g");
    } else {
      await this.page.locator("#history-btn").click();
    }
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await this.page.locator("#terminal-input").evaluate(node => node === document.activeElement), true);
    assert.equal(await this.page.evaluate(() => nativeActions.at(-1)), this.mobile ? "shortcut" : "history-btn");
    await this.page.locator("#scroll-bottom-btn").click();
    assert.equal(await this.page.evaluate(() => nativeActions.at(-1)), "scroll-bottom-btn");
    await this.page.evaluate(() => showTranscript());

    await this.toggle.click();
    await this.page.evaluate(() => {
      AT.app.activeFileKey = "/known|fixture.py";
      document.getElementById("editor-area").classList.remove("hidden");
    });
    await this.conversation.waitFor({state: "hidden"});
    await this.page.locator("#editor-action").focus();
    assert.equal(await this.page.locator("#editor-action").evaluate(node => node === document.activeElement), true);
    await this.page.evaluate(() => {
      AT.app.activeFileKey = null;
      document.getElementById("editor-area").classList.add("hidden");
    });
    await this.toggle.click();
    await this.page.evaluate(() => { document.getElementById("view-git").click(); });
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await this.page.evaluate(() => nativeActions.at(-1)), "view-git");
    await this.page.evaluate(() => { document.getElementById("view-git").setAttribute("aria-selected", "false"); });

    await this.page.evaluate(() => selectTask("north/tasks/a"));
    await this.toggle.click();
    await this.conversation.getByText("Loading conversation…").waitFor();
    await this.page.evaluate(() => { AT.app.projectSlug = AT.project = "next"; emit("data"); });
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await this.page.evaluate(() => {
      const old = pending.shift();
      old.respond();
      window.delay = null;
      return old.request.signal.aborted;
    }), true);
    await this.usage.getByText(this.mobile ? "4K · 45.1%" : "4K request tokens · 45.1% cache",
                               {exact: true}).waitFor();
    await this.toggle.click();
    await this.conversation.waitFor();
    await this.page.evaluate(() => selectTask(null));
    await this.conversation.waitFor({state: "hidden"});
    assert.equal(await this.toggle.count(), 0);
    assert.equal(await this.native.isVisible(), true);
    await this.page.evaluate(() => {
      AT.app.projectSlug = AT.project = "sandbox";
      selectTask("north/tasks/a");
    });
  }

  async checkDetailsAndRemount() {
    await this.usage.focus();
    await this.page.keyboard.press("Enter");
    await this.dialog.getByRole("heading", {name: "Request usage"}).waitFor();
    await this.dialog.getByText("codex · north/tasks/a", {exact: true}).waitFor();
    assert.match(await this.dialog.textContent(), /Some usage is not counted · 1\/2 threads measured.*session record could not be verified/);
    assert.match(await this.dialog.textContent(), /45.1% · 2\/3 events observed/);
    await this.dialog.getByLabel("Include all child requests").check();
    await this.dialog.getByText("2,100", {exact: true}).first().waitFor();
    assert.equal(await this.page.evaluate(() => requests.at(-1).descendants), "true");
    await this.page.keyboard.press("Escape");
    await this.dialog.waitFor({state: "hidden"});
    assert.equal(await this.usage.evaluate(node => node === document.activeElement), true);
    await this.page.evaluate(() => selectTask("north/tasks/zero"));
    await this.usage.getByText(this.mobile ? "0 · 0%" : "0 request tokens · 0% cache", {exact: true}).waitFor();
    assert.equal(await this.usage.getAttribute("aria-label"),
                 "Request usage details: 0 observed tokens; cache hit rate 0%; partial coverage.");

    if (this.mobile) {
      await this.page.evaluate(() => document.body.classList.remove("mobile-sidebar-collapsed"));
    }
    await this.insights.focus();
    await this.page.keyboard.press("Enter");
    await this.dialog.getByRole("heading", {name: "Project insights"}).waitFor();
    await this.dialog.getByText("In progress: 2").waitFor();
    await this.dialog.getByText("Coder: 4").waitFor();
    await this.dialog.getByText("codex · sandbox", {exact: true}).waitFor();
    assert.deepEqual(await this.page.evaluate(() => requests.filter(request => request.type === "insights")
      .map(({project, task, descendants}) => [project, task || null, descendants || null])),
                     [["sandbox", null, null]]);
    assert.equal(await this.dialog.getByRole("button", {name: /Refresh/i}).count(), 0);
    await this.page.keyboard.press("Escape");
    await this.dialog.waitFor({state: "hidden"});
    assert.equal(await this.insights.evaluate(node => node === document.activeElement), true);

    await this.page.evaluate(() => {
      const old = document.getElementById("bottombar");
      const replacement = old.cloneNode(false);
      for (const child of [...old.children]) {
        if (child.id !== "at-usage-meters" && child.id !== "at-conversation-toggle") replacement.append(child);
      }
      old.replaceWith(replacement);
    });
    await this.page.waitForFunction(() => meterEvents.length === 2);
    assert.equal(await this.page.evaluate(() => meterEvents[0].node === meterEvents[1].node &&
      meterEvents[1].valid && meterEvents[1].position && meterEvents[1].native), true);
    assert.equal(await this.native.evaluate(node => node === originals["status-usage"]), true);
    await this.page.evaluate(() => { tick(); emit("select"); });
    assert.equal(await this.page.evaluate(() => meterEvents.length), 2);
    const readings = await this.page.evaluate(() => requests.length);
    await this.page.evaluate(() => { window.hiddenFixture = true; tick(); });
    assert.equal(await this.page.evaluate(() => requests.length), readings);
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [375, 390, 1440]) {
      for (const theme of ["dark", "light"]) {
        const page = await browser.newPage({viewport: {width, height: width < 900 ? 667 : 900}, locale: "en-US"});
        page.setDefaultTimeout(4500);
        const failures = [];
        page.on("pageerror", error => failures.push(error.message));
        await page.route("**/*", route => route.abort());
        const fixture = new InsightsFixture(page, width, theme);
        await fixture.install();
        await fixture.checkMount();
        await fixture.checkFit();
        await fixture.checkConversation();
        await fixture.checkSelectionAndNavigation();
        await fixture.checkDetailsAndRemount();
        assert.deepEqual(failures, []);
        await page.close();
        process.stdout.write(`Conversation and meters DOM: ${width}px ${theme} passed\n`);
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
