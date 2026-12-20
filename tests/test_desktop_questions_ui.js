"use strict";

const assert = require("node:assert/strict");
const {resolve} = require("node:path");
const {chromium} = require("playwright");

const staticRoot = resolve(__dirname, "../termdeck/static");

function row(number, task, partial = {}) {
  return {number, revision: `revision-${number}`, task_id: task, task_title: `Ticket ${task}`,
          blocking: true, question: "Choose the approach", options: ["North", "South"], recommendation: "North",
          status: "open", can_answer: true, error: "", ...partial};
}

class BrowserFixture {
  alpha = [row(1, "root/child"), row(2, "other", {blocking: false})];
  beta = [];
  holdAlpha = false;
  posts = [];
  failure = true;
  holdPost = false;
  postDelay = null;
  postStarted = null;
  gets = 0;

  async route(request) {
    const url = new URL(request.request().url());
    const slug = url.searchParams.get("project");
    if (!url.pathname.startsWith("/api/at/questions")) {
      await request.fulfill({contentType: "text/html", body: `<!doctype html><html data-agentoon-desktop>
        <head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
        <body><main>
        <header id="project-header-row"><button id="attention-bell-btn">Native notifications</button></header>
        <div id="at-sidebar"></div>
        <div id="bottombar">
          ${["history-btn", "terminal-resync-btn", "scroll-bottom-btn", "reveal-session-btn", "attach-btn",
             "problems-toggle", "conversation-outline-toggle", "history-edits-toggle", "history-scroll-bottom"].map(id =>
               `<button type="button" id="${id}" aria-label="${id}"><span class="codicon codicon-bell"></span></button>`).join("")}
          <span class="footer-spacer"></span>
          <div id="bottombar-stats" role="button" tabindex="0">CPU</div>
        </div></main>
        </body></html>`});
    } else if (request.request().method() === "POST") {
      this.posts.push([slug, url.pathname, request.request().postDataJSON()]);
      if (this.holdPost) {
        this.postStarted?.();
        await this.postDelay;
      }
      if (this.failure) {
        this.failure = false;
        this.alpha[0] = {...this.alpha[0], revision: "retry-1", status: "error"};
        await request.fulfill({status: 409, json: {detail: "Not delivered. Retry."}});
      } else {
        this.alpha = this.alpha.filter(question => question.number !== 1);
        await request.fulfill({json: {status: "delivered"}});
      }
    } else {
      this.gets++;
      if (slug === "alpha" && this.holdAlpha) {
        this.alphaStarted?.();
        await this.delay;
      }
      const questions = this[slug];
      await request.fulfill({json: {count: questions.length, questions}}).catch(() => {});
    }
  }

  async setup(browser, {width, usageFirst, reducedMotion = "reduce", light = false}) {
    const page = await browser.newPage({viewport: {width, height: 760}, reducedMotion});
    await page.route("**/*", route => this.route(route));
    await page.goto("https://questions.invalid/");
    for (const asset of ["style.css", "at_sidebar.css", "vendor/codicons/codicon.css", "at_questions.css"]) {
      await page.addStyleTag({path: resolve(staticRoot, asset)});
    }
    await page.addStyleTag({content: `
      main { display:flex; flex-direction: column; width:100%; min-width:0; }
      #at-sidebar { width:min(${width > 900 ? 350 : 288}px, 100%); }
      body.fixture-light { color-scheme: light; --panel:#fff; --panel2:#eee; --border:#484848;
        --text:#151515; --dim:#616161; --accent:#264ba1; --active-border:#5874bd; --active-bg:#edf2ff;
        --ui-scale:.85; --bottom-font-size:12px; --sidebar-font-size:15px; }
      #at-usage-meters { flex:none; }
    `});
    await page.evaluate(({usageFirst, light}) => {
      document.body.classList.toggle("fixture-light", light);
      const item = (id, title, parent_id = null) => ({id, title, parent_id, extra: {interactive: false}});
      window.AT = {
        project: "alpha", app: {projectSlug: "alpha"}, selected: "other", preferences: {},
        items: [item("root", "Parent"), item("root/child", "Child", "root"), item("other", "Other")],
        mountSidebar: () => document.getElementById("at-sidebar"),
        tickets: {metadata: entry => entry.parent_id ? document.createTextNode("Native metadata") : null},
        select() { throw new Error("Inbox must never select a ticket or terminal"); },
      };
      window.setInterval = () => 0;
      window.fixtureMeter = () => {
        const meter = document.createElement("span");
        meter.id = "at-usage-meters";
        meter.textContent = "Context · Usage";
        return meter;
      };
      if (usageFirst) document.getElementById("bottombar").append(fixtureMeter());
    }, {usageFirst, light});
    if (usageFirst) await page.addScriptTag({path: resolve(staticRoot, "at_sidebar.js")});
    await page.addScriptTag({path: resolve(staticRoot, "at_questions.js")});
    if (!usageFirst) await page.addScriptTag({path: resolve(staticRoot, "at_sidebar.js")});
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("at:ready")));
    const parentToggle = page.locator('[data-task-id="root"] .at-toggle');
    await parentToggle.waitFor();
    if ((await parentToggle.getAttribute("aria-expanded")) === "false") await parentToggle.click();
    return page;
  }

  async placement(browser, options) {
    this.alpha = [];
    const page = await this.setup(browser, options);
    const bell = page.locator("#at-questions-bell");
    const stats = page.locator("#bottombar-stats");
    await page.getByRole("button", {name: "Questions, 0 outstanding"}).waitFor();
    await page.waitForFunction(() => !AT.questions.request && !!document.querySelector("#at-tree .at-row"));
    const reads = this.gets;
    const native = await page.locator("#bottombar > button").evaluateAll(nodes =>
      nodes.map(node => [node.id, getComputedStyle(node).display]).filter(([id]) => id !== "at-questions-bell"));
    assert.equal(await bell.evaluate(node => node.nextSibling.id), options.usageFirst ? "at-usage-meters" : "bottombar-stats");
    const dimensions = await bell.boundingBox();
    const reference = await page.locator("#history-btn").boundingBox();
    assert.equal(dimensions.height, reference.height);
    assert.equal(dimensions.width, reference.width);

    await bell.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    assert.equal(await bell.evaluate(node => node === document.activeElement && node.matches(":focus-visible")), true);
    assert.equal(await bell.evaluate(node => getComputedStyle(node).outlineStyle), "solid");
    await page.evaluate(() => {
      window.originalBell = document.getElementById("at-questions-bell");
      window.originalDialog = document.getElementById("at-questions-dialog");
      const bar = document.getElementById("bottombar");
      const previousMeter = bar.querySelector("#at-usage-meters");
      if (previousMeter) previousMeter.replaceWith(fixtureMeter());
      else bar.append(fixtureMeter());
      window.dispatchEvent(new Event("at:meters"));
    });
    assert.equal(await bell.evaluate(node => node.nextSibling.id === "at-usage-meters" && node === document.activeElement), true);
    await page.evaluate(() => {
      const bar = document.getElementById("bottombar");
      bar.querySelector(".footer-spacer").before(bar.querySelector("#at-usage-meters"));
      const observer = new MutationObserver(() => {});
      observer.observe(bar, {childList: true, subtree: false});
      window.dispatchEvent(new Event("at:meters"));
      window.dispatchEvent(new Event("at:meters"));
      window.meterMutations = observer.takeRecords().flatMap(record => [...record.addedNodes])
        .filter(node => node === originalBell).length;
      observer.disconnect();
    });
    assert.equal(await page.evaluate(() => meterMutations), 1);
    assert.equal(await bell.evaluate(node => node.nextSibling.id === "at-usage-meters" && node === document.activeElement), true);
    await page.evaluate(() => {
      const old = document.getElementById("bottombar");
      const bar = old.cloneNode(false);
      for (const child of [...old.children]) if (child !== originalBell) bar.append(child);
      old.replaceWith(bar);
      window.dispatchEvent(new Event("at:meters"));
    });
    assert.equal(await bell.evaluate(node => node === originalBell && node === document.activeElement &&
      node.nextSibling.id === "at-usage-meters"), true);
    await page.evaluate(() => {
      document.querySelector("#at-usage-meters").remove();
      const stats = document.querySelector("#bottombar-stats");
      const nested = document.createElement("div");
      stats.before(nested);
      nested.append(stats);
      window.dispatchEvent(new Event("at:meters"));
    });
    assert.equal(await bell.evaluate(node => node === node.parentElement.lastChild), true);
    assert.equal(await stats.count(), 1);
    assert.equal(await page.locator("#at-questions-dialog").evaluate(node => node === originalDialog), true);
    assert.equal(await bell.count(), 1);
    assert.equal(await page.locator("#at-questions-dialog").count(), 1);
    assert.deepEqual(await page.locator("#bottombar > button").evaluateAll(nodes =>
      nodes.map(node => [node.id, getComputedStyle(node).display]).filter(([id]) => id !== "at-questions-bell")), native);
    assert.equal(await page.locator("#attention-bell-btn").count(), 1);
    assert.equal(await page.locator("#attention-bell-btn").isVisible(), false);
    assert.equal(this.gets, reads, "meter events must not read the inbox");

    if (options.width === 375) {
      assert.equal(await page.locator("#bottombar").evaluate(bar => getComputedStyle(bar).overflowX), "auto");
      assert.ok(await page.locator("#bottombar").evaluate(bar => bar.scrollWidth > bar.clientWidth));
      const scroll = await page.locator("#bottombar").evaluate(bar => {
        bar.scrollLeft = 16;
        const before = bar.scrollLeft;
        window.dispatchEvent(new Event("at:meters"));
        return {before, after: bar.scrollLeft};
      });
      assert.ok(scroll.before > 0);
      assert.equal(scroll.after, scroll.before);
    }
    assert.equal(await bell.locator(".codicon").evaluate(node => getComputedStyle(node).fontSize),
      options.light ? "12px" : "14px");
    const geometry = await this.rowGeometry(page);
    assert.equal(geometry["root/child"].row.height, 35);
    this.alpha = Array.from({length: 105}, (_, i) => row(i + 1, "root/child"));
    await page.evaluate(() => AT.questions.refresh(true));
    assert.equal(await bell.getAttribute("aria-label"), "Questions, 105 outstanding");
    assert.equal(await bell.locator(".at-questions-count").textContent(), "99+");
    assert.equal((await bell.boundingBox()).width, dimensions.width);
    const marks = page.locator(".at-question-mark");
    assert.equal(await marks.count(), 2);
    assert.deepEqual(await this.rowGeometry(page), geometry);
    const child = page.locator('[data-task-id="root/child"]');
    assert.match(await child.locator(".at-task-title").ariaSnapshot(), /105 outstanding questions/);
    assert.equal(await child.locator(".at-question-mark").evaluate(mark => {
      const badge = mark.getBoundingClientRect();
      return document.elementFromPoint(badge.x + badge.width / 2, badge.y + badge.height / 2)
        .classList.contains("at-task-title");
    }), true, "attention icon must share the title's hit target");
    assert.equal(await child.locator(".at-question-mark").evaluate(mark => getComputedStyle(mark).animationName),
      options.reducedMotion === "no-preference" ? "at-question-pulse" : "none");

    const parentToggle = page.locator('[data-task-id="root"] .at-toggle');
    await parentToggle.click();
    assert.equal(await marks.count(), 1);
    this.alpha = [row(1, "root/child")];
    await page.evaluate(() => AT.questions.refresh(true));
    await parentToggle.click();
    await child.locator('[role="img"][aria-label^="1 outstanding question"]').waitFor();
    await page.evaluate(() => {
      const old = document.querySelector('[data-task-id="root/child"]');
      const next = old.cloneNode(true);
      next.querySelector(".at-question-mark").remove();
      const help = document.createElement("span");
      help.id = "fixture-help";
      help.hidden = true;
      help.textContent = "Native description";
      document.body.append(help);
      next.querySelector(".at-task-title").setAttribute("aria-describedby", help.id);
      old.replaceWith(next);
    });
    await child.locator('[role="img"][aria-label^="1 outstanding question"]').waitFor();
    const accessibility = await page.context().newCDPSession(page);
    const {root} = await accessibility.send("DOM.getDocument");
    const {nodeId} = await accessibility.send("DOM.querySelector", {
      nodeId: root.nodeId, selector: '[data-task-id="root/child"] .at-task-title',
    });
    const {nodes: axNodes} = await accessibility.send("Accessibility.getPartialAXTree", {nodeId, fetchRelatives: false});
    assert.match(axNodes[0].description.value, /Native description.*1 outstanding question/);
    await accessibility.detach();
    await child.locator(".at-task-title").evaluate(title => { title.textContent = "Child renamed"; });
    await child.locator('[role="img"][aria-label^="1 outstanding question"]').waitFor();
    await child.locator(".at-task-title").evaluate(title => { title.textContent = "Child"; });
    await child.locator('[role="img"][aria-label^="1 outstanding question"]').waitFor();
    assert.equal(await marks.count(), 2);
    this.alpha = [];
    await page.evaluate(() => AT.questions.refresh(true));
    assert.equal(await marks.count(), 0);
    assert.equal(await child.locator(".at-task-title").getAttribute("aria-describedby"), "fixture-help");
    assert.deepEqual(await this.rowGeometry(page), geometry);
    await page.close();
  }

  rowGeometry(page) {
    return page.locator("#at-tree [data-task-id]").evaluateAll(rows => Object.fromEntries(rows.map(row => {
      const bounds = node => node.getBoundingClientRect().toJSON();
      const title = row.querySelector(".at-task-title");
      const range = document.createRange();
      range.selectNode([...title.childNodes].find(node => node.nodeType === Node.TEXT_NODE));
      return [row.dataset.taskId, {row: bounds(row), label: range.getBoundingClientRect().toJSON(),
        controls: [...row.querySelectorAll(".at-task-title, .at-icon, .at-meta")].map(bounds)}];
    })));
  }

  async usageIntegration(browser) {
    const page = await this.setup(browser, {width: 1440, usageFirst: false});
    await page.evaluate(() => {
      AT.selected = null;
      document.querySelector("main").id = "main";
      const usage = document.createElement("span");
      usage.id = "status-usage";
      usage.textContent = "Native context";
      document.getElementById("bottombar").prepend(usage);
    });
    const bell = page.locator("#at-questions-bell");
    await bell.focus();
    await page.addStyleTag({path: resolve(staticRoot, "at_usage.css")});
    await page.addScriptTag({path: resolve(staticRoot, "at_usage.js")});
    await page.waitForFunction(() => document.querySelector("#at-questions-bell").nextSibling?.id === "at-usage-meters");
    assert.equal(await bell.evaluate(node => node === document.activeElement), true);
    await page.evaluate(() => {
      const old = document.getElementById("bottombar");
      const bar = old.cloneNode(false);
      const usage = document.createElement("span");
      usage.id = "status-usage";
      usage.textContent = "Replacement context";
      bar.append(usage);
      old.replaceWith(bar);
    });
    await page.waitForFunction(() => document.getElementById("at-questions-bell")?.nextSibling?.id === "at-usage-meters");
    assert.equal(await page.locator("#at-usage-meters #status-usage").textContent(), "Replacement context");
    assert.equal(await bell.evaluate(node => node === document.activeElement), true);
    await page.close();
  }

  async keyboardAndProgress(browser, light = false) {
    const page = await this.setup(browser, {width: 1000, usageFirst: false, light});
    // The shared dialog look lives in at_core.css, which the real page loads.
    await page.addStyleTag({path: resolve(staticRoot, "at_core.css")});
    await page.getByRole("button", {name: "Questions, 2 outstanding"}).click();
    const dialog = page.getByRole("dialog", {name: "Questions"});
    const answer = dialog.getByRole("textbox");
    const send = dialog.getByRole("button", {name: "Answer"});
    const styles = await dialog.evaluate(node => {
      const title = node.querySelector(".modal-title");
      const button = node.querySelector(".modal-primary");
      const probe = document.createElement("span");
      probe.style.color = "var(--accent)";
      node.append(probe);
      const result = [getComputedStyle(title).textTransform, getComputedStyle(title).color,
        getComputedStyle(button).backgroundColor, getComputedStyle(node).borderRadius, getComputedStyle(probe).color];
      probe.remove();
      return result;
    });
    // One dialog look with TermDeck's own dialogs: plain title, accent primary button, 8px corners.
    assert.equal(styles[0], "none");
    assert.notEqual(styles[1], styles[4]);
    assert.equal(styles[2], styles[4]);
    assert.equal(styles[3], "8px");
    const output = "/Volumes/T1/data/trash/agentoon-integration2/ui-polishes/questions-popup-native-";
    await page.screenshot({path: output + (light ? "light" : "dark") + ".png"});
    await answer.fill("Proposal");
    await answer.press("Enter");
    assert.equal(this.posts.length, 0);
    assert.equal(await answer.inputValue(), "Proposal\n");
    this.holdPost = true;
    let releasePost;
    this.postDelay = new Promise(resolve => { releasePost = resolve; });
    const started = new Promise(resolve => { this.postStarted = resolve; });
    await page.evaluate(() => {
      window.progressStart = performance.now();
      document.querySelector("textarea").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", metaKey: true, bubbles: true, cancelable: true}));
      window.progressElapsed = performance.now() - window.progressStart;
    });
    await started;
    assert.ok(await page.evaluate(() => progressElapsed) < 200);
    assert.equal(await dialog.locator(".at-question-progress").isVisible(), true);
    await page.screenshot({path: output + "sending.png"});
    await page.evaluate(() => document.querySelector("textarea").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", metaKey: true, bubbles: true, cancelable: true})));
    assert.equal(this.posts.length, 1);
    releasePost();
    await dialog.locator(".at-question-error").waitFor();
    assert.equal(await answer.inputValue(), "Proposal\n");
    assert.equal(await send.isEnabled(), true);
    await page.screenshot({path: output + "error.png"});
    await page.waitForFunction(() => !AT.questions.request);
    this.holdPost = false;
    this.holdAlpha = true;
    let releaseGet;
    this.delay = new Promise(resolve => { releaseGet = resolve; });
    const getStarted = new Promise(resolve => { this.alphaStarted = resolve; });
    await answer.press("Control+Enter");
    await getStarted;
    assert.match(await dialog.textContent(), /#2 · Ticket other/);
    assert.equal(this.posts.length, 2);
    releaseGet();
    await page.close();
  }

  async run(browser) {
    const page = await this.setup(browser, {width: 375, usageFirst: false});
    const bell = page.getByRole("button", {name: /Questions,/});
    await page.getByRole("button", {name: "Questions, 2 outstanding"}).waitFor();
    assert.equal(await page.locator("#attention-bell-btn").isVisible(), false);
    assert.equal(await page.locator("#attention-bell-btn").count(), 1);
    const ancestor = page.locator('[data-task-id="root"] .at-question-mark');
    assert.match(await ancestor.getAttribute("aria-label"), /1 outstanding question/);
    assert.equal(await ancestor.evaluate(node => getComputedStyle(node).animationName), "none");

    await bell.click();
    const dialog = page.getByRole("dialog", {name: "Questions"});
    assert.equal(await dialog.isVisible(), true);
    assert.ok((await dialog.boundingBox()).width <= 375);
    assert.match(await dialog.textContent(), /#1 · Ticket root\/child · Blocking · Go to request/);
    await dialog.getByRole("button", {name: "Next"}).click();
    assert.match(await dialog.textContent(), /#2 · Ticket other · Nonblocking · Go to request/);
    await dialog.getByRole("button", {name: "Previous"}).click();
    // ⌥Q cycles questions once the dialog (and its Next button) exists.
    await page.evaluate(() => AT.questions.openNext());
    assert.match(await dialog.textContent(), /#2 · Ticket other/);
    await page.evaluate(() => AT.questions.openNext());
    assert.match(await dialog.textContent(), /#1 · Ticket root\/child/);
    const answer = dialog.getByRole("textbox", {name: "Free-text answer"});
    const send = dialog.getByRole("button", {name: "Answer"});
    assert.equal(await send.isDisabled(), true);
    await answer.fill("My proposal\nwith details");
    await send.click();
    await dialog.locator(".at-question-error").getByText("Not delivered. Retry.").waitFor();
    assert.equal(await answer.inputValue(), "My proposal\nwith details");
    await dialog.getByRole("radio", {name: "South"}).check();
    await send.click();
    await page.getByRole("button", {name: "Questions, 1 outstanding"}).waitFor();
    assert.equal(await ancestor.count(), 0);
    assert.deepEqual(this.posts, [
      ["alpha", "/api/at/questions/1/answer", {answer: "My proposal\nwith details", revision: "revision-1"}],
      ["alpha", "/api/at/questions/1/answer", {answer: "South", revision: "retry-1"}],
    ]);
    assert.equal(await page.evaluate(() => window.AT.selected), "other");
    await page.keyboard.press("Escape");
    assert.equal(await dialog.isVisible(), false);
    assert.equal(await bell.evaluate(node => node === document.activeElement), true);

    this.holdAlpha = true;
    let resume;
    this.delay = new Promise(resolve => { resume = resolve; });
    const started = new Promise(resolve => { this.alphaStarted = resolve; });
    await page.evaluate(() => { void AT.questions.refresh(true); });
    await started;
    await page.evaluate(() => {
      AT.app.projectSlug = "beta";
      window.dispatchEvent(new Event("at:data"));
    });
    await page.getByRole("button", {name: "Questions, 0 outstanding"}).waitFor();
    resume();
    await bell.click();
    await dialog.getByText("No more questions.").waitFor();
    assert.equal(await page.locator(".at-question-mark").count(), 0);
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  try {
    await new BrowserFixture().placement(browser, {width: 1440, usageFirst: true, reducedMotion: "no-preference"});
    await new BrowserFixture().placement(browser, {width: 375, usageFirst: false, light: true});
    await new BrowserFixture().usageIntegration(browser);
    await new BrowserFixture().run(browser);
    await new BrowserFixture().keyboardAndProgress(browser);
    await new BrowserFixture().keyboardAndProgress(browser, true);
    console.log("Questions UI: wide/mobile placement, usage and sidebar integration, and answer flow passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
