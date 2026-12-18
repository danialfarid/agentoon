"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const vm = require("node:vm");

const repository = resolve(__dirname, "..");
const read = (name) => readFileSync(resolve(repository, "termdeck/static", name), "utf8");
const origin = "http://127.0.0.1:18550";
const task = "north/review + résumé";
const focus = "north/sub folder";
const managed = "north/jobs/run 1";
const live = "north";
const alphaItems = [
  {id: "first"}, {id: live, status: "in_progress"}, {id: task, parent_id: live},
  {id: focus, parent_id: live}, {id: managed, parent_id: task, extra: {execution_only: true}},
];

class Element {
  children = [];
  parentNode = null;
  hidden = false;
  textContent = "";

  setAttribute(name, value) { this[name] = value; }

  replaceChildren(...children) {
    this.children = children;
    for (const child of children) child.parentNode = this;
  }
}

class HistoryFixture {
  writes = [];

  constructor(window, address) {
    this.window = window;
    this.entries = [{url: new URL(address, origin), state: null}];
    this.index = 0;
  }

  get url() { return this.entries[this.index].url; }
  get state() { return this.entries[this.index].state; }
  get pushes() { return this.writes.filter(([kind]) => kind === "push").length; }
  get replacements() { return this.writes.filter(([kind]) => kind === "replace").length; }

  replaceState(state, _, path) {
    this.writes.push(["replace", path]);
    this.entries[this.index] = {url: new URL(path, this.url), state};
  }

  pushState(state, _, path) {
    this.writes.push(["push", path]);
    const url = new URL(path, this.url);
    this.entries.splice(++this.index, Infinity, {url, state});
  }

  go(direction) {
    this.index += direction;
    const event = new Event("popstate");
    event.state = this.state;
    this.window.dispatchEvent(event);
  }

  back() { this.go(-1); }
}

class BrowserFixture {
  window = new EventTarget();
  slot = new Element();
  events = [];
  requests = [];
  timers = [];
  navigation = [];
  drillCalls = [];
  fileReturns = 0;

  constructor(address, {branded = true} = {}) {
    const browser = this;
    const history = this.history = new HistoryFixture(this.window, address);
    const location = {
      origin,
      get href() { return history.url.href; },
      get pathname() { return history.url.pathname; },
      get search() { return history.url.search; },
      get hash() { return history.url.hash; },
      reload: () => this.navigation.push(["reload", history.url.pathname]),
    };
    const context = this.context = vm.createContext({
      window: this.window, location, history,
      document: {
        documentElement: {hasAttribute: (name) => branded && name === "data-agentoon-desktop"},
        getElementById: (id) => id === "session-list" ? this.slot : null,
        createElement: () => new Element(),
      },
      fetch: (url, options) => {
        const result = Promise.withResolvers();
        this.requests.push({...result, url, options});
        return result.promise;
      },
      CustomEvent, URL, URLSearchParams, AbortSignal, AbortController, DOMException,
      setInterval: (callback) => this.timers.push(callback),
      SESSION_LIST_REFRESH_MS: 1000,
      FILES_SIDE_PANEL_TABS: ["project", "search", "git"],
      FILE_ROUTE_NAV_KINDS: ["file", "open-file", "file-history", "file-history-path", "path"],
    });
    context.TermdeckApp = class {
      projectSlug = decodeURIComponent(history.url.pathname.split("/")[2]);
      worktree = "root";
      ready = Promise.withResolvers();
      openFiles = new Map();
      activeFileKey = null;
      sideView = "terminals";
      nativeRefreshCount = 0;
      nativeReady = false;
      statusConnected = false;

      worktreeForUrlSegment(id) { return ["root", "branch"].includes(id) ? {id} : null; }
      stateWorktreeId() { return this.worktree; }
      encodedProjectWorktreePath() {
        return `/p/${encodeURIComponent(this.projectSlug)}/${this.worktree}`;
      }
      encodedFileModeWorktreePath() {
        return `/f/${encodeURIComponent(this.projectSlug)}/${this.worktree}`;
      }
      relativeNavigationPathForFileKey(key) { return key?.split("|")[1] || ""; }
      encodedRelativeFilePath(path) { return path.split("/").map(encodeURIComponent).join("/"); }
      titlePresentation() { return {text: "Native title"}; }
      stripTitleStatusPrefixes(text) { return text; }
      session(id) { return id === "native" ? {session_id: id} : null; }
      worktreeRoot() { return "/fixture"; }
      setSideView(view) { this.sideView = view; }
      renderList() { browser.navigation.push(["legacy render"]); }
      runAction(action) { browser.navigation.push(["action", action]); }
      keybindingDefinitions() { return [{id: "new-terminal"}, {id: "switch-project"}]; }
      connectStatusStream() { this.statusConnected = true; }
      rememberDeckAddress() {}
      closeGitReview() {}
      activate(id) { browser.navigation.push(["terminal", id]); }

      async refresh() {
        this.nativeRefreshCount++;
        await this.ready.promise;
        this.nativeReady = true;
      }

      openFile(root, path) {
        const key = `${root}|${path}`;
        this.openFiles.set(key, {root, path});
        this.activateFile(key);
      }

      activateFile(key) {
        this.activeFileKey = key;
        browser.navigation.push(["file", key]);
      }

      navigateBackFromActiveFile() {
        this.activeFileKey = null;
        this.replaceNav({kind: "init"});
      }
    };
    this.window.setInterval = (callback) => this.timers.push(callback);
    for (const event of ["ready", "data", "select"]) {
      this.window.addEventListener(`at:${event}`, ({detail}) => this.events.push({
        event, project: detail.project, selected: detail.selected, task: this.parameter("task"),
      }));
    }
    this.#installNativeMethods();
    vm.runInContext(read("at_core.js"), context);
    this.app = new context.TermdeckApp();
    this.app.initialNav = this.history.url.pathname.startsWith("/f/") ?
      {kind: "path", selector: "doc.txt", view: "project"} : null;
  }

  get at() { return this.window.AT; }
  parameter(name) { return this.history.url.searchParams.get(name); }

  boot() { return this.app.init(); }

  peers() {
    this.at.sidebar = {drill: id => {
      this.drillCalls.push(id);
      this.drill(id);
    }};
    this.at.sessions = {
      returnFromFile: () => {
        this.fileReturns++;
        this.app.activeFileKey = null;
        this.app.pushNav({kind: "init"});
      },
      refreshSelection: () => this.navigation.push(["refresh selection"]),
    };
  }

  drill(id) { this.window.dispatchEvent(new CustomEvent("at:drill", {detail: {id}})); }

  respond(index, items = alphaItems) {
    this.answer(index, {items, domains: ["src"], preferences: {order: []}});
  }

  answer(index, body, status = 200) {
    const response = {ok: status === 200, status,
      headers: {"get": () => "application/json"}, json: () => vm.runInContext(
        `JSON.parse(${JSON.stringify(JSON.stringify(body))})`, this.context)};
    this.requests[index].resolve(response);
  }

  #installNativeMethods() {
    const source = read("app.js");
    const init = source.slice(source.indexOf("  async init() {"), source.indexOf("  async loadAccessMode() {"));
    const startup = init.slice(init.indexOf('    window.addEventListener("popstate"'), init.indexOf("    const scheduleLayoutFit"));
    const tail = init.slice(init.indexOf("    const initialRefresh"));
    const methods = source.slice(source.indexOf("  navUrl(state) {"), source.indexOf("  isTypingTarget(e) {"));
    vm.runInContext(`Object.assign(TermdeckApp.prototype, {
      async init() { ${startup} ${tail},
      ${methods.replace(/^  }$/gm, "  },")}
    });`, this.context);
  }
}

class FoundationSmoke {
  static address(path, values = {}) {
    const url = new URL(path, origin);
    for (const [name, value] of Object.entries(values)) url.searchParams.set(name, value);
    return url.href;
  }

  static async run() {
    this.assets();
    await this.legacy();
    await this.deepLinkAndHistory();
    await this.pendingHistoryIntent();
    await this.pendingAndCrossProject();
    await this.defaultsAndDeletion();
    await this.fileWithoutPeers();
  }

  static async legacy() {
    const browser = new BrowserFixture(this.address("/p/alpha/root", {task}), {branded: false});
    await browser.boot();
    const {app, history} = browser;
    assert.equal(app.nativeReady, false);
    assert.equal(app.statusConnected, false);
    assert.equal(browser.at, undefined);
    assert.equal(browser.parameter("task"), null);
    assert.equal(app.navUrl({kind: "term", id: "native"}), "/p/alpha/root/native#Native%20title");
    app.applyNavState({kind: "path", selector: "native"});
    assert.equal(history.url.pathname, "/p/alpha/root/native");
    assert.deepEqual(browser.navigation, [["terminal", "native"]]);
    app.ready.resolve();
    await new Promise(setImmediate);
    assert.equal(app.statusConnected, true);
  }

  static async deepLinkAndHistory() {
    const browser = new BrowserFixture(this.address("/p/alpha/root", {task, focus}));
    const {app, history} = browser;
    const boot = browser.boot();
    assert.equal(browser.parameter("task"), task);
    assert.equal(browser.parameter("focus"), focus);
    assert.equal(browser.at, undefined);
    assert.equal(browser.requests.length, 0);
    app.ready.resolve();
    await boot;
    assert.equal(app.statusConnected, true);
    assert.equal(browser.at.items.length, 0);
    assert.equal(browser.at.selected, null);
    assert.deepEqual(browser.events.map(({event}) => event), ["ready"]);
    browser.peers();
    const at = browser.at;
    const mount = at.mountSidebar();
    const mountedChild = new Element();
    mount.replaceChildren(mountedChild);
    app.renderList();
    assert.equal(at.mountSidebar().children[0], mountedChild);
    assert.equal(at.refresh(), at.refresh());
    browser.timers[1]();
    assert.equal(browser.requests.length, 1);
    await browser.timers[0]();
    assert.equal(app.nativeRefreshCount, 2);
    browser.respond(0);
    await at.refresh();
    assert.equal(at.selected, task);
    assert.deepEqual(browser.drillCalls, [focus]);
    assert.equal(history.pushes, 0);
    assert.match(history.url.search, /north%2Freview\+%2B\+r%C3%A9sum%C3%A9/);
    assert.equal(browser.events.at(-1).selected, browser.events.at(-1).task);

    const inFlight = at.refresh();
    at.select(managed);
    at.select(managed);
    browser.drill(task);
    browser.drill(task);
    assert.equal(history.pushes, 2);
    assert.equal(browser.parameter("task"), managed);
    assert.equal(browser.parameter("focus"), task);
    const latest = history.writes.length;
    const events = browser.events.length;
    browser.respond(1);
    await inFlight;
    assert.equal(history.writes.length, latest);
    assert.equal(browser.events.length, events);

    const beforeBack = at.refresh();
    history.back();
    assert.equal(at.refresh(), beforeBack);
    assert.equal(browser.parameter("focus"), focus);
    assert.equal(at.selected, managed);
    assert.deepEqual(browser.drillCalls, [focus, focus]);
    history.back();
    assert.equal(at.selected, task);
    assert.equal(browser.events.at(-1).selected, task);
    history.go(1);
    assert.equal(at.selected, managed);
    assert.equal(browser.events.at(-1).selected, managed);
    history.go(1);
    assert.equal(browser.parameter("focus"), task);
    assert.deepEqual(browser.drillCalls, [focus, focus, task]);
    const restored = browser.events.length;
    browser.answer(2, {detail: "fixture unavailable"}, 503);
    await beforeBack;
    assert.equal(at.selected, managed);
    assert.equal(browser.events.length, restored);
    assert.equal(history.writes.length, latest);
    const recovered = at.refresh();
    browser.respond(3);
    await recovered;
    assert.equal(browser.events.length, restored);
    assert.equal(history.writes.length, latest);
    assert.deepEqual(browser.drillCalls, [focus, focus, task]);
    browser.drill(null);
    assert.equal(at.selected, managed);
    assert.equal(browser.parameter("focus"), null);

    const taskBeforeFiles = history.pushes;
    app.pushNav({kind: "term", id: "native"});
    assert.equal(history.pushes, taskBeforeFiles);
    app.openFile("/fixture", "doc.txt");
    app.setSideView("git");
    const file = {kind: "file", key: app.activeFileKey, view: "git", return_to: "native"};
    app.pushNav(file);
    const nativeState = history.state;
    browser.drill(focus);
    assert.equal(history.state, nativeState);
    assert.equal(history.url.pathname, "/f/alpha/root/doc.txt");
    assert.equal(browser.parameter("view"), "git");
    assert.equal(browser.parameter("task"), managed);
    const fileEntry = history.url.href;
    const old = history.pushes;
    const hold = at.refresh();
    browser.respond(4);
    await hold;
    assert.equal(app.activeFileKey, "/fixture|doc.txt");
    assert.equal(history.pushes, old);
    at.select(managed);
    assert.equal(history.pushes, old + 1);
    assert.equal(browser.fileReturns, 1);
    assert.equal(app.activeFileKey, null);
    assert.equal(history.url.pathname, "/p/alpha/root");
    assert.equal(browser.parameter("focus"), focus);
    assert.equal(app.lastNavUrl, history.url.pathname + history.url.search);
    const filePoll = at.refresh();
    history.back();
    assert.equal(history.url.href, fileEntry);
    assert.equal(history.state, nativeState);
    assert.equal(app.activeFileKey, "/fixture|doc.txt");
    assert.equal(app.sideView, "git");
    const beforeResume = browser.events.length;
    const writes = history.writes.length;
    history.go(1);
    assert.equal(app.activeFileKey, null);
    assert.equal(app.sideView, "terminals");
    assert.equal(browser.fileReturns, 2);
    assert.equal(browser.events.length, beforeResume + 1);
    assert.equal(browser.events.at(-1).event, "select");
    assert.equal(browser.events.at(-1).selected, managed);
    browser.answer(5, {detail: "fixture unavailable"}, 503);
    await filePoll;
    assert.equal(browser.events.length, beforeResume + 1);
    const caughtUp = at.refresh();
    browser.respond(6);
    await caughtUp;
    assert.equal(browser.events.length, beforeResume + 1);
    assert.equal(history.writes.length, writes);
    assert.equal(browser.events.filter(event => event.event === "select").every(({task, selected}) => task === selected), true);
  }

  static async pendingHistoryIntent() {
    const unknownTask = "not-in-snapshot", unknownFocus = "old-scope";
    const path = "/p/alpha/root";
    const browser = new BrowserFixture(this.address(path, {task, focus}));
    browser.app.ready.resolve();
    await browser.boot();
    browser.peers();
    const {at, history} = browser;
    browser.respond(0);
    await at.refresh();

    history.pushState({kind: "init"}, "", this.address(path, {task: unknownTask, focus: unknownFocus}));
    const unknownUrl = history.url.href;
    history.pushState({kind: "init"}, "", this.address(path, {task: managed}));
    history.go(0);
    assert.equal(at.selected, managed);
    assert.deepEqual(browser.drillCalls, [focus, null]);

    const held = at.refresh();
    const writes = history.writes.length;
    history.back();
    assert.equal(at.selected, null);
    assert.equal(history.url.href, unknownUrl);
    assert.equal(browser.events.at(-1).task, unknownTask);
    assert.deepEqual(browser.drillCalls, [focus, null]);
    browser.answer(1, {detail: "fixture unavailable"}, 503);
    await held;
    assert.equal(at.selected, null);
    assert.equal(history.url.href, unknownUrl);
    assert.equal(history.writes.length, writes);

    const later = at.refresh();
    history.go(1);
    assert.equal(at.selected, managed);
    assert.equal(history.writes.length, writes);
    browser.respond(2, alphaItems.filter(item => item.id !== managed));
    await later;
    assert.equal(at.selected, live);
    assert.equal(browser.parameter("task"), live);
    assert.equal(history.replacements, 2);
    assert.equal(history.writes.length, writes + 1);

    history.back();
    assert.equal(at.selected, null);
    assert.equal(history.url.href, unknownUrl);
    browser.respond(3);
    await at.refresh();
    assert.equal(at.selected, live);
    assert.equal(browser.parameter("task"), live);
    assert.equal(browser.parameter("focus"), null);
    assert.equal(history.writes.length, writes + 2);
    assert.deepEqual(browser.drillCalls, [focus, null]);
    const repairedEvents = browser.events.length;
    const repeat = at.refresh();
    browser.respond(4);
    await repeat;
    assert.equal(browser.events.length, repairedEvents);
    assert.equal(history.writes.length, writes + 2);
  }

  static async pendingAndCrossProject() {
    const browser = new BrowserFixture(this.address("/f/alpha/root/doc.txt", {task: managed, focus}));
    browser.app.ready.resolve();
    await browser.boot();
    const {at, app, history} = browser;
    assert.equal(browser.parameter("task"), managed);
    assert.equal(browser.parameter("focus"), focus);
    assert.equal(at.sidebar, undefined);
    browser.answer(0, {detail: "fixture temporarily unavailable"}, 404);
    await at.refresh();
    assert.equal(browser.parameter("task"), managed);
    assert.equal(at.selected, null);
    const alpha = at.refresh();
    history.replaceState({kind: "init"}, "", this.address("/p/beta/root", {task: managed, focus}));
    app.projectSlug = "beta";
    const beta = at.refresh();
    assert.equal(browser.requests[1].options.signal.aborted, true);
    browser.respond(2, [{id: "beta-root"}]);
    await beta;
    browser.respond(1);
    await alpha;
    assert.equal(browser.parameter("task"), "beta-root");
    assert.equal(browser.parameter("focus"), null);
    assert.equal(at.selected, "beta-root");
    assert.equal(at.item(managed), undefined);

    const original = history.url.href;
    app.projectSlug = "gamma";
    assert.equal(app.navUrl({kind: "init"}), "/p/gamma/root");
    assert.equal(history.url.href, original);
  }

  static async defaultsAndDeletion() {
    for (const [selection, scope, expected] of [[null, focus, focus], ["BAD", focus, focus], [null, null, live]]) {
      const browser = new BrowserFixture(this.address("/p/alpha/root", {
        ...(selection ? {task: selection} : {}), ...(scope ? {focus: scope} : {}),
      }));
      browser.app.ready.resolve();
      await browser.boot();
      browser.respond(0);
      await browser.at.refresh();
      assert.equal(browser.at.selected, expected);
      assert.equal(browser.parameter("task"), expected);
      assert.equal(browser.history.pushes, 0);
      const deleted = browser.at.refresh();
      browser.respond(1, []);
      await deleted;
      assert.equal(browser.parameter("task"), null);
      assert.equal(browser.parameter("focus"), null);
      assert.equal(browser.at.selected, null);
      assert.equal(browser.history.pushes, 0);
    }
  }

  static async fileWithoutPeers() {
    const browser = new BrowserFixture(this.address("/f/alpha/root/doc.txt", {task, focus}));
    browser.app.ready.resolve();
    await browser.boot();
    const {at, app, history} = browser;
    browser.respond(0);
    await at.refresh();
    app.activeFileKey = "/fixture|doc.txt";
    history.replaceState({kind: "file", key: app.activeFileKey, view: "project", return_to: "native"}, "",
      browser.history.url.href);
    at.select(task);
    assert.equal(app.activeFileKey, null);
    assert.equal(history.pushes, 1);
    history.back();
    browser.respond(1);
    await at.refresh();
    assert.equal(app.activeFileKey, "/fixture|doc.txt");
    assert.equal(at.selected, task);
    assert.equal(history.pushes, 1);
  }

  static assets() {
    const html = read("index.html");
    const boot = html.indexOf('src="/static/app_boot.js"');
    for (const peer of ["core", "sidebar", "tickets", "sessions", "usage", "settings"]) {
      const js = html.indexOf(`src="/static/at_${peer}.js"`);
      const css = html.indexOf(`href="/static/at_${peer}.css"`);
      assert(js > 0 && js < boot && css > 0 && css < boot);
    }
    assert.match(html, /id="mobile-history-controls"/);
    assert.doesNotMatch(read("at_core.css"), /at-task-preview|at-preview-copy|#worktree-header-row|#history-head/);
  }
}

const timeout = setTimeout(() => { throw new Error("Desktop smoke did not settle"); }, 5000);
FoundationSmoke.run().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => clearTimeout(timeout));
