const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const staticDir = path.join(__dirname, "..", "termdeck", "static");
const asset = (name, encoding = "utf8") => fs.readFileSync(path.join(staticDir, name), encoding);
const fixtureUrl = "https://tickets.fixture.invalid/";
const appSource = asset("app.js");
const rootEstimates = "#at-tree > .at-branch > .at-row .at-ticket-estimates";

async function installFixture(page, sidebarWidth, standalone = false) {
  await page.setContent(`
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <aside id="sidebar"><div id="sidebar-header"><div id="project-header-row"></div></div>
      <div id="session-list"><div id="at-sidebar"></div></div>
    </aside>
    <main id="main"><div id="history-area"><div id="rows">
      <button id="transcript-item" type="button">Transcript entry</button>
      <input id="transcript-compose" aria-label="Transcript input">
    </div></div></main>`);
  await page.evaluate(({width, html, standalone}) => {
    document.documentElement.toggleAttribute("data-agentoon-desktop", !standalone);
    document.documentElement.style.setProperty("--fixture-sidebar-width", width + "px");
    if (matchMedia("(pointer: coarse)").matches) document.body.classList.add("mobile-touch-layout");
    const native = new DOMParser().parseFromString(html, "text/html");
    const main = document.getElementById("main");
    for (const id of ["bottombar", "session-description-drawer"]) main.append(native.getElementById(id));
    for (const id of ["notebook-toggle", "file-tabs-bar", "editor-area", "git-review-area", "terminal-area", "conversation-outline"]) {
      const placeholder = document.createElement("div");
      placeholder.id = id;
      main.append(placeholder);
    }
  }, {width: sidebarWidth, html: asset("index.html"), standalone});
  const codicons = asset("vendor/codicons/codicon.css").replace(/url\("\.\/codicon\.ttf[^"]*"\)/,
    `url("data:font/ttf;base64,${asset("vendor/codicons/codicon.ttf", "base64")}")`);
  await page.addStyleTag({content: codicons + ["style.css", "at_sidebar.css", "at_tickets.css"].map(name => asset(name)).join("\n")
    + `#sidebar { width: var(--fixture-sidebar-width); min-width: var(--fixture-sidebar-width); }
       #rows { flex: 1; min-height: 0; overflow: auto; padding: 12px; }`});
  await page.addScriptTag({content: asset("vendor/marked.min.js")});
  await page.addScriptTag({content: asset("../../filebrowser/static/file_browser_shared.js")});
  for (const file of ["app.js", "app_markdown_files.js", "app_misc_ui.js"]) {
    await page.addScriptTag({content: asset(file)});
  }
  await page.addScriptTag({content: asset("dialogs.js")});
  const bindingStart = appSource.indexOf('    this.$("session-description-toggle").onclick');
  const bindingEnd = appSource.indexOf('    this.$("reveal-session-btn").onclick', bindingStart);
  assert.ok(bindingStart >= 0 && bindingEnd > bindingStart);
  await page.addScriptTag({content:
    "window.bindDescription = function () {\n" + appSource.slice(bindingStart, bindingEnd) + "\n};"});
  await page.addScriptTag({content: asset("at_sidebar.js")});
  await page.addScriptTag({content: asset("at_tickets.js")});
  await page.evaluate(standalone => {
    window.calls = [];
    window.refreshes = 0;
    window.sideClicks = 0;
    window.results = {};
    window.ticketReads = [];
    window.holdTicketReads = false;
    window.emit = type => dispatchEvent(new Event("at:" + type));
    const a = {
      id: "north/tasks/a", parent_id: null, status: "backlog", title: "Analyze quarterly reporting coverage", summary: "Hello **team**.",
      notes: "- Keep separate", size: "S", impact: 5, priority_level: 4, eta_date: "2028-01-05",
      created_est: new Date(Date.now() - 4.1 * 3600 * 1000).toISOString(),
      extra: {kind: "task", interactive: true, done_count: 3, total_count: 5, active_seconds: 2107},
    };
    const leaf = {...a.extra, done_count: 0, total_count: 1};
    const b = {...a, id: "north/tasks/b", title: "Backfill company facts", summary: "Different ticket", size: null,
      impact: 5, effort: 4.5, priority_level: 1, eta_date: null, extra: leaf};
    const c = {...b, id: "north/tasks/c", title: "Check defaults", effort: null, impact: null, priority_level: null};
    const child = (name, parent, status, extra = leaf) => ({...b, id: parent.id + "/" + name,
      parent_id: parent.id, title: name, status, extra});
    const phase = child("Phase", a, "done", {...leaf, done_count: 9, total_count: 9});
    const nested = child("Nested", phase, "done");
    const open = child("Open", phase, "backlog");
    const complete = child("Complete", a, "done");
    const single = child("Single", a, "backlog");
    const actualSingle = child("One child", c, "backlog");
    const worker = child("worker", b, "backlog", {...leaf, kind: "code"});
    const reader = child("Reader", b, "done", {...leaf, kind: "reader"});
    const ops = child("Ops", a, "done", {...leaf, kind: "ops"});
    const storageKey = "fixture-estimates";
    const stored = () => JSON.parse(localStorage.getItem(storageKey) || "{}");
    const restore = (items, estimates) => items.map(item => ({...item, ...estimates[item.id]}));
    const app = Object.assign(Object.create(TermdeckApp.prototype), {
      $: id => document.getElementById(id),
      agentoonDesktop: true, projectSlug: "sandbox", activeId: "", activeFileKey: null, historyOpen: true,
      sideView: "terminals", sessionDescriptionEditingId: "", sessionDescriptionSaveTimer: 0,
      settings: {sidebar_text_color: "#d5dbe5"},
      touchMobileLayoutEnabled: () => matchMedia("(pointer: coarse)").matches,
      session: id => id === "fixture-terminal" ? {session_id: id, description: "Native text"} : null,
      sessionSupportsTranscript: () => false, usesTranscriptFirstSession: () => false,
      refocusActiveInputAfterToolbarAction: () => { throw new Error("Native close must not refocus"); },
    });
    for (const name of [
      "updateTerminalDebugPreview", "updateHistoryFilterControls", "updateProblemsAvailability", "updateShortcutTitles",
      "updateTerminalHistoryMoreButton", "syncFileHistorySurface", "renderHistoryMeta", "updateHistoryThinkingIndicator",
      "renderHistoryQueue", "fitActive", "updateEventlyDemoFeatureBanner",
    ]) app[name] = () => {};
    bindDescription.call(app);
    window.outside = {transcript: 0, toolbar: 0};
    app.$("transcript-item").onclick = () => { outside.transcript++; };
    app.$("attach-btn").onclick = () => { outside.toolbar++; };
    if (standalone) {
      Object.assign(app, {
        agentoonDesktop: false, activeId: "fixture-terminal", readOnlyMode: true,
        titlePresentation: () => ({text: "Fixture terminal"}),
        refocusActiveInputAfterToolbarAction: () => { outside.nativeFocus = true; },
      });
      window.standaloneApp = app;
      app.applyMainLayout();
      return;
    }
    let poll = null;
    window.AT = {
      app, project: "sandbox", selected: a.id,
      items: restore([a, b, c, worker, reader, ops, nested, phase, open, complete, single, actualSingle], stored()),
      domains: ["north"], preferences: {order: []},
      sessions: {layout() {}, usesSavedTranscriptStyle: () => false, historyProcessing: () => null},
      item(id = this.selected) { return this.items.find(item => item.id === id); },
      select(id) { this.selected = id; emit("select"); },
      mountSidebar() { return document.getElementById("at-sidebar"); },
      async api(route, request = {}) {
        calls.push({route, ...request, project: this.project});
        if (results.respond) return results.respond(route, request);
        const {id, ...changes} = request.body;
        const data = stored();
        data[id] = {...data[id], ...changes};
        localStorage.setItem(storageKey, JSON.stringify(data));
        return {ok: true};
      },
      refresh() {
        refreshes++;
        if (poll) return poll;
        const snapshot = stored();
        if (!holdTicketReads) {
          this.items = restore(this.items, snapshot);
          emit("data");
          return Promise.resolve();
        }
        poll = new Promise(resolve => {
          ticketReads.push(() => {
            this.items = restore(this.items, snapshot);
            emit("data");
            resolve();
          });
        }).finally(() => { poll = null; });
        return poll;
      },
    };
    emit("ready");
    app.applyMainLayout();
    const sidebar = document.getElementById("at-sidebar");
    sidebar.addEventListener("click", () => { sideClicks++; });
    sidebar.addEventListener("dblclick", () => { sideClicks++; });
    window.setSelection = id => AT.select(id);
  }, standalone);
  if (standalone) return;
  const parent = page.locator('.at-row[data-task-id="north/tasks/b"]');
  await parent.waitFor();
  await revealChild(parent, page.locator('.at-row[data-task-id="north/tasks/b/worker"]'), "backlog");
  await page.evaluate(() => { sideClicks = 0; });
}

async function checkMetadata(page, sidebarWidth) {
  const estimates = page.locator(rootEstimates);
  assert.equal(await estimates.count(), 3);
  assert.deepEqual(await estimates.allTextContents(), ["", "", ""]);
  const values = [
    ["Priority: 4", "Impact: 5", "Effort level: 2 (S)", "EI: 2.5 (5 ÷ 2)", "End date: 2028-01-05", "4 of 6 subtasks complete"],
    ["Priority: 1", "Impact: 5", "Effort level: 4 (L, 4.5 legacy points)", "EI: 1.25", "1 of 2 subtasks complete"],
    ["Priority: 3", "Impact: 3", "Effort level: 3 (M)", "EI: 1", "0 of 1 subtask complete"],
  ];
  for (let index = 0; index < values.length; index++) {
    const button = estimates.nth(index);
    for (const field of values[index]) {
      assert.ok((await button.getAttribute("title")).includes(field), `${field} | ${await button.getAttribute("title")}`);
      assert.ok((await button.getAttribute("aria-label")).includes(field));
    }
    assert.equal(await button.locator(':scope > [aria-hidden="true"] svg[focusable="false"]').count(), 3);
  }
  const parent = page.locator('.at-row[data-task-id="north/tasks/a"]');
  const single = page.locator('.at-row[data-task-id="north/tasks/c"]');
  const workerParent = page.locator('.at-row[data-task-id="north/tasks/b"]');
  const worker = page.locator('.at-row[data-task-id="north/tasks/b/worker"]');
  assert.equal(await parent.locator(".at-ticket-count").textContent(), "4/6");
  assert.equal(await single.locator(".at-ticket-count").textContent(), "0/1");
  assert.equal(await workerParent.locator(".at-ticket-count").textContent(), "1/2");
  for (const row of [parent, worker]) {
    const timing = row.locator(".at-ticket-time");
    assert.equal(await timing.textContent(), "35m/4h");
    assert.match(await timing.getAttribute("title"), /Active: 35m 7s\nElapsed: 4h.*Created:/);
    assert.equal(await timing.isVisible(), sidebarWidth >= 435);
  }
  const date = parent.locator("time");
  assert.equal(await date.isVisible(), sidebarWidth >= 375);
  assert.equal(await date.getAttribute("title"), "End date: 2028-01-05");
  assert.equal(await date.getAttribute("datetime"), "2028-01-05");
  assert.notEqual(await date.textContent(), "2028-01-05");
  assert.equal(await page.locator("#at-tree time").count(), 1);
  assert.equal(await worker.locator(".at-ticket-estimates").count(), 1);
  assert.equal(await worker.locator(".at-kind.codicon-code").getAttribute("title"), "Coder request");

  const layout = await parent.evaluate(row => {
    const bounds = row.getBoundingClientRect();
    const cells = [...row.querySelectorAll(":scope > button, .at-ticket-estimates, time, .at-ticket-time, .at-ticket-count")]
      .filter(cell => cell.getClientRects().length > 0).map(cell => cell.getBoundingClientRect());
    return {bounds, cells, title: row.querySelector(".at-task-title").getBoundingClientRect(), text: row.querySelector(".at-task-title").title};
  });
  assert.match(layout.text, /Analyze quarterly reporting coverage/);
  assert.ok(layout.title.width >= 76, `usable title at ${sidebarWidth}px; got ${layout.title.width}px`);
  assert.ok(layout.cells.every(cell => cell.left >= layout.bounds.left && cell.right <= layout.bounds.right), "controls fit the row");
  const middle = cell => cell.y + cell.height / 2;
  assert.equal(layout.bounds.height, 35, `sidebar row height at ${sidebarWidth}px`);
  assert.ok(layout.cells.every(cell => Math.abs(middle(cell) - middle(layout.title)) <= 2),
            `metadata, title and controls share one line at ${sidebarWidth}px`);
}

function geometry(button) {
  return [...button.children].map(slot => {
    const svg = slot.firstElementChild;
    const viewport = svg.getBoundingClientRect();
    return {
      slot: slot.getBoundingClientRect().width, viewport: [viewport.width, viewport.height],
      offset: viewport.y - button.getBoundingClientRect().y, color: getComputedStyle(slot).color,
      paths: [...svg.children].map(path => {
        const {x, y, width, height} = path.getBBox();
        const stroke = parseFloat(getComputedStyle(path).strokeWidth);
        const screen = path.getScreenCTM();
        const length = path.getTotalLength();
        const tip = path.getPointAtLength(length).matrixTransform(screen);
        return {x, y, width, height, stroke, fill: getComputedStyle(path).fill,
          tip: [tip.x - viewport.x, tip.y - viewport.y]};
      }),
    };
  });
}

async function checkGeometry(page) {
  const samples = page.locator("#icon-samples .at-ticket-estimates");
  const ratios = [[1, 5], [1, 4], [1, 3], [1, 2], [1, 1], [5, 2], [5, 1]];
  await page.evaluate(values => {
    const samples = document.createElement("div");
    samples.id = "icon-samples";
    const item = AT.item();
    const sizes = ["XS", "S", "M", "L", "XL"];
    for (const [i, [impact, effort]] of values.entries()) {
      samples.append(AT.tickets.metadata({...item, priority_level: Math.min(i + 1, 5),
        size: sizes[effort - 1], impact, eta_date: null}));
    }
    document.getElementById("rows").append(samples);
  }, ratios);
  const metrics = [];
  for (const sample of await samples.all()) metrics.push(await sample.evaluate(geometry));
  assert.equal(metrics.length, ratios.length);
  assert.equal(new Set(metrics[0].map(glyph => glyph.color)).size, 3);
  for (const glyph of metrics.flat()) {
    assert.equal(glyph.slot, metrics[0][0].slot);
    assert.equal(glyph.offset, metrics[0][0].offset);
    assert.deepEqual(glyph.viewport, metrics[0][0].viewport);
    for (const path of glyph.paths) {
      assert.ok(path.stroke > 0 && path.fill === "none");
      assert.ok(path.x - path.stroke / 2 > 0 && path.y - path.stroke / 2 > 0);
      assert.ok(path.x + path.width + path.stroke / 2 < 20 && path.y + path.height + path.stroke / 2 < 20);
    }
  }
  for (const sizes of [metrics.slice(0, 5).map(row => row[0]), metrics.slice(0, 5).map(row => row[2]).reverse()]) {
    for (const [i, glyph] of sizes.entries()) {
      const path = glyph.paths[0];
      assert.ok(Math.abs(path.x + path.width / 2 - 10) < .05);
      assert.ok(Math.abs(path.y + path.height / 2 - 10) < .05);
      const last = sizes[i - 1]?.paths[0];
      if (last) assert.ok(path.width > last.width + 1 && path.height > last.height + 1 && path.stroke > last.stroke + .2);
    }
  }
  const tips = metrics.map(row => row[1].paths[1].tip);
  for (let i = 1; i < tips.length; i++) {
    assert.ok(tips[i][0] > tips[i - 1][0], "needle sweeps monotonically");
    assert.ok(Math.hypot(tips[i][0] - tips[i - 1][0], tips[i][1] - tips[i - 1][1]) > .8, "fractional ratios move visibly");
  }
  await page.locator("#icon-samples").evaluate(node => node.remove());
}

function glass(dialog, field) {
  return dialog.locator(`.at-estimate-glass[data-field="${field}"]`);
}

function filled(column) {
  return column.locator(".at-estimate-segment.is-filled").count();
}

async function checkGlassGeometry(dialog) {
  const columns = await dialog.locator(".at-estimate-glass").evaluateAll(nodes => nodes.map(column => {
    const badge = column.querySelector(".at-estimate-badge");
    return {
      letter: badge.textContent, color: getComputedStyle(badge).color,
      solids: [...column.querySelectorAll(".at-estimate-segment")].map(cell => {
        const {top, left, right, bottom, height, width} = cell.getBoundingClientRect();
        const css = getComputedStyle(cell);
        return {top, left, right, bottom, height, width, minHeight: css.minHeight, padding: css.padding,
          title: cell.title, label: cell.getAttribute("aria-label"), text: cell.textContent, type: cell.type};
      }),
    };
  }));
  assert.deepEqual(columns.map(column => column.letter), ["P", "I", "E"]);
  assert.equal(new Set(columns.map(column => column.color)).size, 3);
  for (const [index, column] of columns.entries()) {
    assert.equal(column.solids.length, 5);
    for (const [offset, cell] of column.solids.entries()) {
      assert.ok(cell.width >= 23 && cell.height >= 13 && cell.height < 20);
      assert.equal(cell.minHeight, "0px");
      assert.equal(cell.padding, "0px");
      assert.equal(cell.text, "");
      assert.equal(cell.type, "button");
      assert.equal(cell.title, cell.label);
      assert.match(cell.title, new RegExp(`^${["Priority", "Impact", "Effort"][index]} level ${5 - offset}`));
      if (offset) assert.ok(cell.top > column.solids[offset - 1].bottom);
      if (index) assert.ok(cell.left > columns[index - 1].solids[0].right);
    }
  }
}

async function assertGlass(column, value, level) {
  const cells = column.locator(".at-estimate-segment");
  assert.equal(await column.locator(".at-estimate-value").textContent(), String(value));
  assert.equal(await filled(column), level);
  assert.deepEqual(await cells.evaluateAll(nodes => nodes.map(node => [
    node.classList.contains("is-filled"), node.getAttribute("aria-pressed") === "true",
  ])), Array.from({length: 5}, (_, index) => [5 - index <= level, 5 - index === level]));
}

async function checkMobileGlasses(page) {
  const anchor = page.locator('[data-at-ticket-edit="north/tasks/a"]');
  const title = page.locator('.at-row[data-task-id="north/tasks/a"] .at-task-title');
  const before = await title.boundingBox();
  await anchor.tap();
  const dialog = page.getByRole("dialog", {name: "Ticket estimates"});
  await checkGlassGeometry(dialog);
  const box = await dialog.boundingBox();
  assert.ok(box.x >= 0 && box.x + box.width <= 375);
  assert.equal(await dialog.evaluate(node => node.scrollWidth), Math.round(box.width - 2));
  assert.deepEqual(await title.boundingBox(), before);
  await dialog.getByRole("button", {name: "Priority level 2", exact: true}).tap();
  await assertGlass(glass(dialog, "priority_level"), 2, 2);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", priority_level: 2});
  await dialog.getByRole("button", {name: "Done"}).tap();
  await dialog.waitFor({state: "detached"});
  assert.equal(await page.evaluate(() => calls.length), 1);
}

async function checkEstimateEditor(page) {
  const estimates = page.locator(rootEstimates);
  const dialog = page.getByRole("dialog", {name: "Ticket estimates"});
  const done = dialog.getByRole("button", {name: "Done", exact: true});
  const date = dialog.locator('input[type="date"]');
  const priority = glass(dialog, "priority_level");
  const impact = glass(dialog, "impact");
  const effort = glass(dialog, "size");
  const priority5 = dialog.getByRole("button", {name: "Priority level 5", exact: true});
  const impact4 = dialog.getByRole("button", {name: "Impact level 4", exact: true});
  const effortL = dialog.getByRole("button", {name: "Effort level 4 (L)", exact: true});
  await estimates.nth(0).press("Enter");
  assert.equal(await dialog.isVisible(), true);
  await estimates.nth(0).dispatchEvent("dblclick");
  assert.equal(await page.locator(".at-crumbs .at-crumb").count(), 0);
  const anchor = await estimates.nth(0).boundingBox();
  const popup = await dialog.boundingBox();
  assert.equal(popup.y, anchor.y + anchor.height + 8);
  await checkGlassGeometry(dialog);
  await assertGlass(priority, 4, 4);
  await assertGlass(impact, 5, 5);
  await assertGlass(effort, "S", 2);
  const beforeHover = await priority5.evaluate(cell => getComputedStyle(cell).backgroundColor);
  await priority5.hover();
  assert.ok(await priority5.evaluate(cell => cell.classList.contains("is-preview-add")));
  assert.notEqual(await priority5.evaluate(cell => getComputedStyle(cell).backgroundColor), beforeHover);
  await done.hover();
  assert.equal(await priority5.evaluate(cell => cell.classList.contains("is-preview-add")), false);
  await page.keyboard.press("Shift+Tab");
  await date.focus();
  await page.keyboard.press("Shift+Tab");
  const focusedEffort = effort.getByRole("button", {name: "Effort level 1 (XS)", exact: true});
  assert.equal(await focusedEffort.evaluate(cell => cell === document.activeElement && cell.matches(":focus-visible")), true);
  assert.equal(await effort.locator(".is-preview-drop").count(), 1);
  await page.keyboard.press("Tab");
  assert.equal(await effort.locator(".is-preview-drop").count(), 0);
  await page.evaluate(() => {
    window.pickerCalls = 0;
    document.querySelector('input[type="date"]').showPicker = () => { pickerCalls++; };
  });
  await date.click();
  assert.equal(await page.evaluate(() => pickerCalls), 1);
  await date.press("Alt+ArrowDown");
  assert.equal(await page.evaluate(() => pickerCalls), 2);
  const original = await estimates.nth(0).evaluate(geometry);
  await page.evaluate(() => {
    window.focusAnchor = document.querySelector('[data-at-ticket-edit="north/tasks/a"]');
    holdTicketReads = true;
    void AT.refresh();
  });
  await priority5.press("Enter");
  await assertGlass(priority, 5, 5);
  assert.equal(await priority5.evaluate(cell => cell === document.activeElement), true);
  assert.deepEqual(await page.evaluate(() => calls.at(-1)), {
    route: "tickets", project: "sandbox", method: "PATCH", body: {id: "north/tasks/a", priority_level: 5},
  });
  await done.click();
  await dialog.waitFor({state: "detached"});
  assert.equal(await page.evaluate(() => focusAnchor === document.activeElement), true);
  assert.deepEqual(await estimates.nth(0).evaluate(geometry), original);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", priority_level: 5});
  assert.equal(await page.evaluate(() => ticketReads.length), 1);
  await page.evaluate(() => ticketReads[0]());
  await page.waitForFunction(() => ticketReads.length === 2);
  assert.equal(await page.evaluate(() => AT.item().priority_level), 4);
  assert.deepEqual(await estimates.nth(0).evaluate(geometry), original);
  await page.evaluate(() => { ticketReads[1](); holdTicketReads = false; });
  await page.waitForFunction(() => focusAnchor.title.includes("Priority: 5"));
  assert.equal(await page.evaluate(() => focusAnchor.isConnected && focusAnchor === document.activeElement), true);
  assert.equal(await page.evaluate(() => ticketReads.length), 2);
  await estimates.nth(0).press("Enter");
  await assertGlass(priority, 5, 5);
  await page.evaluate(() => {
    results.respond = () => new Promise((_resolve, reject) => {
      window.rejectEstimate = () => reject(new Error("Fixture denied impact."));
    });
  });
  await impact4.press("Space");
  await assertGlass(impact, 4, 4);
  assert.equal(await page.evaluate(() => AT.item().impact), 5);
  const pendingCount = await page.evaluate(() => calls.length);
  await effortL.evaluate(button => button.click());
  await done.evaluate(button => button.click());
  assert.equal(await page.evaluate(() => calls.length), pendingCount);
  await page.evaluate(() => { delete results.respond; rejectEstimate(); });
  assert.equal(await dialog.getByRole("alert").textContent(), "Fixture denied impact. Select the level to retry.");
  await assertGlass(impact, 5, 5);
  assert.equal(await impact4.evaluate(cell => cell === document.activeElement), true);
  await impact4.press("Space");
  await assertGlass(impact, 4, 4);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", impact: 4});
  await effortL.click();
  await assertGlass(effort, "L", 4);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", size: "L"});
  await dialog.getByRole("button", {name: "Clear"}).click();
  assert.equal(await date.inputValue(), "");
  await date.press("Escape");
  assert.equal(await dialog.count(), 0);
  await estimates.nth(0).press("Enter");
  await assertGlass(impact, 4, 4);
  await assertGlass(effort, "L", 4);
  assert.equal(await date.inputValue(), "2028-01-05");
  await date.fill("2030-01-01");
  const prior = await page.evaluate(() => calls.length);
  await page.locator("#transcript-item").click();
  assert.equal(await dialog.count(), 0);
  assert.equal(await page.evaluate(() => calls.length), prior);
  await estimates.nth(0).press("Enter");
  assert.equal(await date.inputValue(), "2028-01-05");
  await dialog.getByRole("button", {name: "Clear"}).click();
  await page.evaluate(() => { results.respond = () => { throw new Error("Fixture denied date."); }; });
  await done.click();
  assert.equal(await dialog.getByRole("alert").textContent(), "Fixture denied date. Use Done to retry.");
  assert.equal(await date.inputValue(), "");
  await assertGlass(effort, "L", 4);
  await page.evaluate(() => { delete results.respond; });
  await done.click();
  await dialog.waitFor({state: "detached"});
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", eta_date: null});

  const savedGeometry = await estimates.nth(0).evaluate(geometry);
  assert.ok(savedGeometry[0].paths[0].height > original[0].paths[0].height);
  assert.ok(savedGeometry[2].paths[0].width > original[2].paths[0].width);
  assert.notDeepEqual(savedGeometry[1].paths[1].tip, original[1].paths[1].tip);
  const savedTitle = await estimates.nth(0).getAttribute("title");
  assert.match(savedTitle, /Priority: 5\nImpact: 4\nEffort level: 4 \(L\)\nEI: 1 \(4 ÷ 4\)/);
  assert.doesNotMatch(savedTitle, /End date/);
  assert.equal(await page.evaluate(() => sideClicks), 0);
  await estimates.nth(1).click();
  await assertGlass(effort, "L", 4);
  await page.evaluate(() => { document.querySelector('input[type="date"]').showPicker = undefined; });
  await date.press("Alt+ArrowDown");
  await date.fill("2029-01-20");
  await done.click();
  await dialog.waitFor({state: "detached"});
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/b", eta_date: "2029-01-20"});
  assert.equal(await page.evaluate(() => AT.selected), "north/tasks/a");
  await estimates.nth(2).click();
  await assertGlass(priority, 3, 3);
  await assertGlass(impact, 3, 3);
  await assertGlass(effort, "M", 3);
  await done.click();
  await estimates.nth(0).click();
  const edits = await page.evaluate(() => {
    window.detachedSegment = document.querySelector(".at-estimate-segment");
    setSelection("north/tasks/b");
    return calls.length;
  });
  await dialog.waitFor({state: "detached"});
  await page.evaluate(() => detachedSegment.click());
  assert.equal(await page.evaluate(() => calls.length), edits);
  await page.evaluate(() => setSelection("north/tasks/a"));
  await estimates.nth(0).click();
  await page.evaluate(() => { AT.app.projectSlug = "another-project"; });
  await impact4.click();
  await date.fill("2031-01-01");
  await done.click();
  assert.equal(await page.evaluate(() => calls.length), edits);
  await page.evaluate(() => emit("data"));
  await dialog.waitFor({state: "detached"});
  await page.evaluate(() => { AT.app.projectSlug = AT.project; emit("data"); });
  await estimates.nth(0).click();
  await page.evaluate(() => {
    results.respond = () => new Promise((_resolve, reject) => {
      window.rejectDetachedEstimate = () => reject(new Error("Detached estimate"));
    });
  });
  await impact4.click();
  await page.evaluate(() => setSelection("north/tasks/b"));
  await dialog.waitFor({state: "detached"});
  await estimates.nth(1).click();
  await page.evaluate(() => { delete results.respond; rejectDetachedEstimate(); });
  await assertGlass(impact, 5, 5);
  assert.equal(await dialog.getByRole("alert").isVisible(), false);
  await done.click();
  await page.evaluate(() => setSelection("north/tasks/a"));
  return {savedGeometry, savedTitle};
}

async function checkHierarchy(page) {
  const parent = page.locator('.at-row[data-task-id="north/tasks/a"]');
  const phase = page.locator('.at-row[data-task-id="north/tasks/a/Phase"]');
  await revealChild(parent, phase);
  assert.equal(await phase.locator(".at-ticket-count").textContent(), "1/2");
  const nested = page.locator('.at-row[data-task-id="north/tasks/a/Phase/Nested"]');
  await revealChild(phase, nested);
  assert.equal(await page.locator('.at-row[data-task-id="north/tasks/a/Phase/Nested"] .at-ticket-count').count(), 0);
  await parent.locator(".at-toggle").click();
  const button = parent.locator(".at-ticket-estimates");
  await button.focus();
  await page.evaluate(() => {
    window.countAnchor = document.activeElement;
    const parent = AT.item();
    const {done_count, total_count, ...extra} = parent.extra;
    parent.extra = extra;
    AT.item("north/tasks/a/Phase/Open").status = "done";
    emit("data");
  });
  assert.equal(await parent.locator(".at-ticket-count").textContent(), "5/6");
  assert.match(await button.getAttribute("aria-label"), /5 of 6 subtasks complete/);
  assert.equal(await page.evaluate(() => countAnchor === document.activeElement), true);
  await page.evaluate(() => {
    AT.item("north/tasks/a/Phase/Open").status = "backlog";
    emit("data");
  });
  assert.equal(await parent.locator(".at-ticket-count").textContent(), "4/6");
}

async function revealChild(parent, child, partition = "done") {
  if (await child.isVisible()) return;
  const toggle = parent.locator(".at-toggle");
  if (await toggle.getAttribute("aria-expanded") !== "true") await toggle.click();
  if (await child.isVisible()) return;
  await parent.locator("..").locator(`:scope > .agent-stack > .agent-stack-children > .at-${partition}-toggle`).click();
}

async function checkCreateAndStatus(page) {
  await page.evaluate(() => {
    results.respond = () => { throw new Error("Fixture write failed"); };
    AT.tickets.create(null, undefined, document.getElementById("rows"));
  });
  const form = page.locator(".at-ticket-create");
  await form.getByLabel("Title").fill("New root");
  await form.getByLabel("Description").fill("A **goal**.");
  await form.getByRole("button", {name: "Create"}).click();
  assert.equal(await form.getByRole("alert").textContent(), "Fixture write failed");
  await page.evaluate(() => emit("data"));
  assert.equal(await form.getByLabel("Description").inputValue(), "A **goal**.");
  await page.evaluate(() => { results.respond = () => ({id: "new-root"}); });
  await form.getByRole("button", {name: "Create"}).click();
  await form.waitFor({state: "detached"});
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {
    description: "New root", goal: "A **goal**.", parent: null, owner: ".",
  });
  await page.evaluate(async () => {
    const previous = calls.length;
    if (await AT.tickets.status("north/tasks/a", "done")) throw new Error("Done without coordinator");
    if (calls.length !== previous) throw new Error("Invalid status write");
    if (!await AT.tickets.status("north/tasks/a", "active")) throw new Error("Open status write failed");
  });
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", status: "in_progress"});
  await page.evaluate(() => {
    AT.tickets.create("north/tasks/a", "south", document.getElementById("rows"));
    AT.app.projectSlug = "another-project";
  });
  await form.getByLabel("Title").fill("Unsent");
  await form.getByLabel("Description").fill("Stayed local");
  await form.getByRole("button", {name: "Create"}).click();
  assert.match(await form.getByRole("alert").textContent(), /Selection changed/);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: "north/tasks/a", status: "in_progress"});
  await page.evaluate(() => { AT.app.projectSlug = AT.project; });
  await form.getByRole("button", {name: "Cancel"}).click();
}

async function dragDescription(page, distance, mobile) {
  const handle = await page.locator("#session-description-resizer").boundingBox();
  const x = Math.round(handle.x + handle.width / 2);
  const y = Math.round(handle.y + handle.height / 2);
  if (mobile) {
    const touch = await page.context().newCDPSession(page);
    await touch.send("Input.dispatchTouchEvent", {type: "touchStart", touchPoints: [{x, y}]});
    await touch.send("Input.dispatchTouchEvent", {type: "touchMove", touchPoints: [{x, y: y + distance}]});
    await touch.send("Input.dispatchTouchEvent", {type: "touchEnd", touchPoints: []});
    await touch.detach();
  } else {
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x, y + distance, {steps: 4});
    await page.mouse.up();
  }
}

async function checkDrawerChrome(page, mobile = false) {
  const callsBefore = await page.evaluate(() => calls.length);
  const clicksBefore = await page.evaluate(() => ({...outside}));
  if (mobile) await page.evaluate(() => {
    document.body.classList.add("mobile-sidebar-collapsed");
    document.documentElement.style.setProperty("--ui-scale", "1.25");
    document.documentElement.style.setProperty("--bottom-font-size", "21px");
  });
  const toggle = page.getByRole("button", {name: "Request description"});
  const drawer = page.locator("#session-description-drawer");
  const activate = control => mobile ? control.tap() : control.click();
  const measure = () => page.evaluate(() => {
    const main = document.getElementById("main").getBoundingClientRect();
    const bar = document.getElementById("bottombar").getBoundingClientRect();
    const panel = document.getElementById("session-description-drawer");
    const rect = panel.getBoundingClientRect();
    const computed = getComputedStyle(panel);
    return {left: rect.left - main.left, width: rect.width, mainWidth: main.width, height: rect.height,
      gap: bar.top - rect.bottom, room: bar.top - main.top, color: computed.backgroundColor,
      padding: computed.padding, radius: computed.borderRadius, shadow: computed.boxShadow};
  });
  assert.equal(await page.locator("#bottombar #session-description-toggle .codicon-note").count(), 1);
  const closeIcon = page.locator("#main > #session-description-drawer #session-description-close .codicon-close");
  assert.equal(await closeIcon.count(), 1);
  assert.equal(await closeIcon.evaluate(node => getComputedStyle(node).fontFamily), "codicon");
  assert.notEqual(await closeIcon.evaluate(node => getComputedStyle(node, "::before").content), "none");
  assert.equal(await page.locator("#session-description-drawer, .at-ticket-description").count(), 1);
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  assert.equal(await drawer.isVisible(), false);
  await activate(toggle);
  assert.equal(await toggle.getAttribute("aria-pressed"), "true");
  await page.evaluate(() => {
    const app = AT.app;
    app.applyMainLayout();
    app.activeFileKey = "fixture.txt";
    app.applyMainLayout();
    app.activeFileKey = null;
    app.applyMainLayout();
  });
  assert.equal(await drawer.isVisible(), true);
  assert.equal(await toggle.isVisible(), true);
  const base = await measure();
  assert.equal(base.left, 0);
  assert.equal(base.width, base.mainWidth);
  assert.ok(Math.abs(base.gap) < 1);
  if (mobile) assert.equal(base.width, 375);
  await drawer.evaluate(node => node.classList.remove("at-task-description"));
  const native = await measure();
  await drawer.evaluate(node => node.classList.add("at-task-description"));
  for (const key of ["width", "height", "color", "padding", "radius", "shadow"]) assert.equal(base[key], native[key], key);
  await dragDescription(page, -65, mobile);
  assert.ok((await measure()).height >= base.height + 60);
  assert.equal(await drawer.isVisible(), true);
  assert.equal(await page.evaluate(() => document.body.classList.contains("resizing-session-description")), false);
  await page.evaluate(() => { document.getElementById("main").style.height = "160px"; });
  await page.waitForFunction(() => {
    const bar = document.getElementById("bottombar").getBoundingClientRect();
    const drawer = document.getElementById("session-description-drawer").getBoundingClientRect();
    return drawer.height <= bar.top - 5;
  });
  const small = await measure();
  assert.ok(small.height <= small.room - 5.0);
  assert.ok(Math.abs(small.gap) < 1);
  await page.evaluate(() => { document.getElementById("main").style.removeProperty("height"); });
  await drawer.evaluate(node => node.style.removeProperty("height"));
  await activate(drawer.getByRole("button", {name: "Close description editor"}));
  assert.equal(await drawer.isVisible(), false);

  const entry = page.locator("#transcript-item");
  await activate(toggle);
  await activate(entry);
  assert.equal(await page.evaluate(() => outside.transcript), clicksBefore.transcript + 1);
  assert.equal(await drawer.isVisible(), false);
  await activate(toggle);
  await activate(page.locator("#attach-btn"));
  assert.equal(await page.evaluate(() => outside.toolbar), clicksBefore.toolbar + 1);
  assert.equal(await drawer.isVisible(), false);
  await activate(toggle);
  const composer = page.locator("#transcript-compose");
  await composer.focus();
  await page.keyboard.press("Escape");
  assert.equal(await drawer.isVisible(), false);
  assert.equal(await composer.evaluate(node => node === document.activeElement), true);
  await page.evaluate(() => {
    setSelection("north/tasks/a/Phase");
    AT.app.applyMainLayout();
  });
  await activate(toggle);
  assert.equal(await drawer.isVisible(), true);
  assert.equal(await drawer.getByRole("button", {name: "Edit description"}).isVisible(), false);
  await activate(toggle);
  await page.evaluate(() => setSelection("north/tasks/a"));
  assert.equal(await page.evaluate(() => calls.length), callsBefore);
}

async function checkDescription(page) {
  const toggle = page.getByRole("button", {name: "Request description"});
  const panel = page.getByRole("dialog", {name: "Request description"});
  const drawer = page.locator("#session-description-drawer");
  const edit = panel.getByRole("button", {name: "Edit description"});
  const cancel = panel.getByRole("button", {name: "Cancel"});
  const save = panel.getByRole("button", {name: "Save"});
  const text = panel.getByLabel("Description (Markdown)");
  const callsBefore = await page.evaluate(() => calls.length);
  await page.evaluate(() => {
    AT.item().summary = "Hello **team**. [safe](https://example.invalid/a) [bad](javascript:alert%281%29) "
      + '<img src="https://example.invalid/load" onerror="window.bad=true" alt="alt">'
      + "<script>window.bad=true</script>";
    emit("data");
  });
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await panel.locator("strong").textContent(), "team");
  assert.equal(await panel.locator("a[href]").count(), 1);
  assert.equal(await panel.locator("script, img, [onerror]").count(), 0);
  assert.equal(await panel.getByText("Keep separate").isVisible(), true);
  const original = await page.evaluate(() => AT.item().summary);
  await edit.click();
  await text.fill("");
  await page.locator("#transcript-item").click();
  assert.equal(await drawer.isVisible(), false);
  await page.evaluate(() => setSelection("north/tasks/b"));
  await toggle.click();
  assert.equal(await panel.getByText("Different ticket").isVisible(), true);
  await page.evaluate(() => setSelection("north/tasks/a"));
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await text.inputValue(), "");
  await page.evaluate(() => { AT.project = AT.app.projectSlug = "other-project"; emit("data"); });
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await edit.isVisible(), true);
  await page.evaluate(() => { AT.project = AT.app.projectSlug = "sandbox"; emit("data"); });
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await text.inputValue(), "");
  assert.equal(await page.evaluate(() => calls.length), callsBefore);

  await text.fill("My **draft**");
  await page.evaluate(() => {
    window.originalInput = document.getElementById("session-description-input");
    AT.item().summary = "Remote change";
    emit("data");
    AT.app.activeId = "fixture-terminal";
    AT.app.sessionDescriptionEditingId = "fixture-terminal";
    AT.app.applyMainLayout();
    AT.app.scheduleSessionDescriptionSave();
  });
  await page.evaluate(async () => AT.app.saveSessionDescriptionEditor());
  assert.equal(await text.inputValue(), "My **draft**");
  assert.equal(await text.evaluate(node => node === originalInput && node === document.activeElement), true);
  assert.equal(await page.evaluate(() => AT.app.sessionDescriptionSaveTimer), 0);
  await page.evaluate(() => { results.respond = () => { throw new Error("Description changed elsewhere"); }; });
  await save.click();
  assert.equal(await panel.getByRole("status").textContent(), "Description changed elsewhere");
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {
    id: "north/tasks/a", field: "summary", previous: original, markdown: "My **draft**",
  });
  await cancel.click();
  assert.equal(await panel.getByText("Remote change").isVisible(), true);

  await edit.click();
  await text.fill("Retry my draft");
  await page.evaluate(() => {
    results.respond = () => new Promise((_resolve, reject) => {
      window.failWrite = () => reject(new Error("Fixture write failed"));
    });
  });
  await save.click();
  await page.evaluate(() => setSelection("north/tasks/b"));
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  await page.evaluate(() => failWrite());
  assert.equal(await panel.getByText("Different ticket").isVisible(), true);
  assert.equal(await panel.getByRole("status").textContent(), "");
  await page.evaluate(() => setSelection("north/tasks/a"));
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await text.inputValue(), "Retry my draft");
  assert.equal(await panel.getByRole("status").textContent(), "Fixture write failed");
  await text.fill("New draft");
  await page.evaluate(() => {
    results.respond = (_route, {body}) => new Promise(resolve => {
      window.finishWrite = () => { AT.item(body.id).summary = body.markdown; resolve({ok: true}); };
    });
  });
  await save.click();
  await page.evaluate(() => setSelection("north/tasks/b"));
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  await page.evaluate(() => finishWrite());
  assert.equal(await panel.getByText("Different ticket").isVisible(), true);
  await page.evaluate(() => setSelection("north/tasks/a"));
  assert.equal(await drawer.isVisible(), false);
  await toggle.click();
  assert.equal(await panel.getByText("New draft").isVisible(), true);
  assert.equal(await panel.getByText("Keep separate").isVisible(), true);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {
    id: "north/tasks/a", field: "summary", previous: "Remote change", markdown: "New draft",
  });
  await page.evaluate(() => {
    AT.item().summary = Array.from({length: 70}, (_, index) => "Paragraph " + index).join("\n\n");
    emit("data");
  });
  const scroll = panel.locator(".at-task-description-preview");
  assert.equal(await scroll.evaluate(node => node.scrollHeight > node.clientHeight && node.clientHeight > 0), true);
  await toggle.click();
  assert.equal(await drawer.isVisible(), false);
  const preview = await page.evaluate(() => AT.tickets.preview(AT.item("north/tasks/b")).textContent);
  assert.match(preview, /Backfill company facts.*Different ticket.*Keep separate/s);
}

async function routeFixture(page, requested, failures) {
  page.setDefaultTimeout(5000);
  page.on("pageerror", error => failures.push(error.message));
  await page.route("**/*", route => {
    if (route.request().url() === fixtureUrl && route.request().isNavigationRequest()) {
      return route.fulfill({status: 200, contentType: "text/html", body: "<!doctype html><title>Tickets fixture</title>"});
    }
    requested.push(route.request().url());
    return route.abort();
  });
  await page.goto(fixtureUrl);
}

async function checkStandalone(page) {
  await installFixture(page, 395, true);
  const toggle = page.getByRole("button", {name: "Edit session description"});
  await toggle.click();
  const drawer = page.getByRole("dialog", {name: "Session description"});
  assert.equal(await drawer.locator("textarea").inputValue(), "Native text");
  assert.equal(await drawer.locator("textarea").evaluate(node => node.readOnly), true);
  assert.equal(await drawer.getByRole("button", {name: "Edit description"}).count(), 0);
  assert.equal(await page.evaluate(() => standaloneApp.sessionDescriptionEditingId), "fixture-terminal");
  await drawer.getByRole("button", {name: "Close description editor"}).click();
  assert.equal(await drawer.count(), 0);
  assert.equal(await page.evaluate(() => outside.nativeFocus), true);
}

async function checkLifecycle(page) {
  const task = "north/tasks/a/Phase/Open";
  const domain = "north/tasks/domain";
  const note = "Manual **completion** <img src=https://tickets.fixture.invalid/bad>";
  const modal = page.getByRole("dialog", {name: /Mark done:/});
  const confirm = modal.getByRole("button", {name: "Mark done", exact: true});
  const input = modal.getByLabel("Completion note (optional)");
  const banner = page.locator("#bottombar .at-ticket-error");
  await page.evaluate(({task, domain}) => {
    const phase = AT.item("north/tasks/a/Phase");
    AT.items = [...AT.items, {...AT.item(), id: domain, status: "backlog", title: "Domain plan",
      extra: {...AT.item().extra, kind: "domain", interactive: false}}];
    window.finishFixture = {task, reads: 0, applied: null, reply: null};
    const refresh = AT.refresh;
    AT.refresh = async function () {
      if (finishFixture.applied && ++finishFixture.reads === 2) {
        const {id, completion_note} = finishFixture.applied;
        this.items = this.items.map(item => item.id === id ? {...item, status: "done",
          extra: {...item.extra, completion_note}} : item);
      }
      return refresh.call(this);
    };
    results.respond = (route, request) => {
      const {id} = request.body;
      if (route === "tickets/done-preview") return {id, title: AT.item(id).title, confirmation: "fixture-confirmation",
        targets: id === domain ? [] : [{title: phase.title + " <worker>", role: "code", host: "desktop", task: task + "/coder"}]};
      if (route === "tickets/done") return new Promise((resolve, reject) => {
        finishFixture.reply = error => {
          if (error) return reject(new Error(error));
          finishFixture.applied = request.body;
          finishFixture.reads = 0;
          return resolve({ok: true});
        };
      });
      if (route === "tickets" && request.body.status === "backlog") return {ok: true};
      throw new Error("Unexpected fixture route");
    };
  }, {task, domain});
  const phase = page.locator('.at-row[data-task-id="north/tasks/a/Phase"]');
  const parent = page.locator('.at-row[data-task-id="north/tasks/a"]');
  const child = page.locator('.at-row[data-task-id="north/tasks/a/Phase/Open"]');
  await revealChild(parent, phase);
  await revealChild(phase, child, "backlog");
  await page.evaluate(() => {
    const original = AT.tickets.markDone.bind(AT.tickets);
    AT.tickets.markDone = id => {
      AT.tickets.markDone = original;
      return (window.doneAction = original(id));
    };
  });
  await child.getByRole("button", {name: /More actions/}).click();
  await page.locator(".at-task-menu").getByRole("button", {name: "Mark done", exact: true}).click();
  await modal.waitFor();
  assert.match(await modal.textContent(), /Phase <worker>.*code.*desktop/);
  assert.match(await modal.textContent(), /interrupted/);
  assert.equal(await modal.locator("worker").count(), 0);
  assert.equal(await page.evaluate(id => AT.tickets.markDone(id), task), false);
  await input.fill("Do not submit implicitly");
  await input.press("Enter");
  assert.equal(await modal.isVisible(), true);
  await modal.getByRole("button", {name: "Cancel"}).click();
  assert.equal(await page.evaluate(() => doneAction), false);
  await page.evaluate(id => { window.doneAction = AT.tickets.markDone(id); }, task);
  await modal.waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => doneAction), false);
  assert.equal(await page.evaluate(() => calls.filter(call => call.route === "tickets/done").length), 0);

  await page.evaluate(id => { window.doneAction = AT.tickets.markDone(id); }, task);
  await modal.waitFor();
  await page.evaluate(() => { AT.app.projectSlug = "elsewhere"; });
  await confirm.click();
  assert.equal(await page.evaluate(() => doneAction), false);
  await page.evaluate(() => { AT.app.projectSlug = AT.project; AT.app.readOnlyMode = true; });
  assert.equal(await page.evaluate(id => AT.tickets.markDone(id), task), false);
  assert.match(await banner.textContent(), /read-only/);
  await page.evaluate(() => { AT.app.readOnlyMode = false; });

  await page.evaluate(id => { window.doneAction = AT.tickets.markDone(id); }, task);
  await modal.waitFor();
  await confirm.click();
  await page.waitForFunction(() => finishFixture.reply);
  await page.evaluate(() => { finishFixture.reply("Some owned agents may already be stopped."); finishFixture.reply = null; });
  assert.equal(await page.evaluate(() => doneAction), false);
  assert.match(await banner.textContent(), /already be stopped/);
  assert.equal(await page.evaluate(id => AT.item(id).status, task), "backlog");

  await page.evaluate(id => { window.doneAction = AT.tickets.markDone(id); }, task);
  await modal.waitFor();
  await input.fill(note);
  await confirm.click();
  await page.waitForFunction(() => finishFixture.reply);
  assert.equal(await page.evaluate(id => AT.tickets.markDone(id), task), false);
  assert.equal(await page.evaluate(id => AT.item(id).status, task), "backlog");
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: task, confirmation: "fixture-confirmation", completion_note: note});
  await page.evaluate(() => { finishFixture.reply(); finishFixture.reply = null; });
  assert.equal(await page.evaluate(() => doneAction), true);
  assert.equal(await page.evaluate(id => AT.item(id).status, task), "done");
  assert.equal(await page.evaluate(() => finishFixture.reads), 2);
  assert.equal(await page.evaluate(() => AT.selected), "north/tasks/a");
  await page.evaluate(id => setSelection(id), task);
  await page.getByRole("button", {name: "Request description"}).click();
  const drawer = page.locator("#session-description-drawer");
  assert.equal(await drawer.getByText("Completion note", {exact: true}).isVisible(), true);
  assert.equal(await drawer.locator("strong").last().textContent(), "completion");
  assert.equal(await drawer.locator("img").count(), 0);
  await drawer.getByRole("button", {name: "Close description editor"}).click();
  assert.equal(await page.evaluate(id => AT.tickets.status(id, "backlog"), domain), true);
  assert.deepEqual(await page.evaluate(() => calls.at(-1).body), {id: domain, status: "backlog"});
  await page.evaluate(id => { window.doneAction = AT.tickets.markDone(id); }, domain);
  await modal.waitFor();
  assert.match(await modal.textContent(), /No owned agents are running/);
  await modal.getByRole("button", {name: "Cancel"}).click();
  assert.equal(await page.evaluate(() => doneAction), false);
  assert.equal(await page.evaluate(() => typeof AT.tickets.archive), "undefined");
}

async function main() {
  const browser = await chromium.launch({args: ["--disable-background-networking"]});
  try {
    const requested = [];
    const failures = [];
    const mobile = await browser.newPage({viewport: {width: 375, height: 740}, isMobile: true, hasTouch: true});
    await routeFixture(mobile, requested, failures);
    await installFixture(mobile, 250);
    await checkMetadata(mobile, 250);
    await checkMobileGlasses(mobile);
    await checkDrawerChrome(mobile, true);
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 375);
    await mobile.close();

    const page = await browser.newPage({viewport: {width: 1200, height: 800}});
    await routeFixture(page, requested, failures);
    await installFixture(page, 470);
    await checkMetadata(page, 470);
    await page.evaluate(() => document.documentElement.style.setProperty("--fixture-sidebar-width", "395px"));
    await checkMetadata(page, 395);
    await checkGeometry(page);
    await checkHierarchy(page);
    const {savedGeometry, savedTitle} = await checkEstimateEditor(page);
    await checkCreateAndStatus(page);
    await checkDrawerChrome(page);
    await checkDescription(page);
    assert.ok(await page.evaluate(() => refreshes >= 5));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 1200);
    await page.reload();
    await installFixture(page, 395);
    const saved = page.locator('[data-at-ticket-edit="north/tasks/a"]');
    const reloadedGeometry = await saved.evaluate(geometry);
    assert.deepEqual(reloadedGeometry, savedGeometry);
    assert.equal((await saved.getAttribute("title")).split("\nActive:")[0], savedTitle.split("\nActive:")[0]);
    assert.equal(await page.locator('.at-row[data-task-id="north/tasks/a"] time').count(), 0);
    assert.equal(await page.locator('.at-row[data-task-id="north/tasks/b"] time').getAttribute("datetime"), "2029-01-20");
    await saved.press("Enter");
    const editor = page.getByRole("dialog", {name: "Ticket estimates"});
    await assertGlass(glass(editor, "priority_level"), 5, 5);
    await assertGlass(glass(editor, "impact"), 4, 4);
    await assertGlass(glass(editor, "size"), "L", 4);
    await editor.getByRole("button", {name: "Done"}).click();
    assert.equal(await page.evaluate(() => calls.length), 0);
    await checkLifecycle(page);
    const standalone = await browser.newPage({viewport: {width: 1200, height: 800}});
    await routeFixture(standalone, requested, failures);
    await checkStandalone(standalone);
    assert.deepEqual(requested, []);
    assert.deepEqual(failures, []);
    console.log("Desktop tickets: isolated Chromium DOM checks passed");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
