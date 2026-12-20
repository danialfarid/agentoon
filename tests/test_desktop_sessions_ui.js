"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const source = name => readFileSync(join(__dirname, "../termdeck/static", name), "utf8");
const native = source("app.js");
const composerStart = native.indexOf('    this.$("history-send").onclick =');
const composerEnd = native.indexOf('    const historyArea = this.$("history-area");', composerStart);

class BrowserFixture {
  async install(page) {
    await page.route("**/*", route => route.request().url() === "http://fixture.test/p/alpha"
      ? route.fulfill({contentType: "text/html", body: source("index.html").replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
        .replace(/<link\b[^>]*>/gi, "").replace("<html ", '<html data-agentoon-desktop="" ')})
      : route.abort());
    await page.goto("http://fixture.test/p/alpha");
    await page.evaluate(() => history.replaceState(null, "", "?task=left%2Fleaf&focus=left"));
    await page.addStyleTag({content: source("style.css") + "\n" + source("at_sessions.css")});
    await page.addScriptTag({content: readFileSync(join(__dirname, "../filebrowser/static/file_browser_shared.js"), "utf8")});
    for (const file of ["vendor/marked.min.js", "app.js", "app_markdown_files.js", "app_terminal.js", "app_settings_ui.js",
      "app_misc_ui.js", "at_sessions.js"]) await page.addScriptTag({content: source(file)});
    await page.addScriptTag({content: `window.bindFixtureComposer = function () {
      ${native.slice(composerStart, composerEnd)}
    };`});
    await page.evaluate(() => {
      document.documentElement.setAttribute("data-agentoon-desktop", "");
      if (innerWidth <= 900) {
        document.body.classList.add("mobile-touch-layout", "mobile-sidebar-collapsed", "mobile-history-surface");
      }
      const N = TermdeckApp.prototype;
      const win = window;
      win.fixturePolls = [];
      win.setInterval = callback => win.fixturePolls.push(callback);
      win.clearInterval = id => { win.fixturePolls[id - 1] = null; };
      const noop = () => {};
      win.requests = [];
      win.activations = [];
      win.connections = [];
      win.responses = new Map();
      win.taskItems = new Map();
      win.openingPrompts = [];
      win.legacyPages = new Map();
      win.delays = new Map();
      win.deliveries = [];
      win.legacySends = [];
      win.legacyReplies = new Map();
      win.promptReplies = new Map();
      win.bootstrapBusy = true;
      win.confirmRenew = false;
      win.TermdeckDialogs = {confirm: async () => win.confirmReply ? win.confirmReply.promise : win.confirmRenew};
      const app = win.app = Object.create(N);
      Object.assign(app, {
        agentoonDesktop: true, projectSlug: "alpha", worktreeId: "root", activeId: null, activeFileKey: null,
        $: id => document.getElementById(id), sessions: [{session_id: "foreign"}], closedSessions: [], views: new Map(),
        transcriptSessionStates: new Map(), settings: {}, processingStates: new Map(), processingSince: new Map(),
        viewedCompletedSessions: new Set(), historyTurnsBySession: new Map(), historyPendingProcessing: new Map(),
        historyPromptExpandedTurns: new Set(), historySnapshotBuffers: new Map(), historyStreamSessionId: null,
        persistLocalTranscriptDraft: () => assertNoWrite(),
        saveSettingsImmediately: noop, saveSettings: noop,
        recordPromptHistory: noop, scrollHistoryToBottom: noop,
        updateHistorySlashMenu: noop, saveActiveFileViewState: noop, refreshSessionUsage: noop,
        updateEventlyDemoFeatureBanner: noop, updateRecentFilesWatch: noop, updateSizeOwnershipIndicator: noop,
        postVscodeNativeSession: noop, syncMobileSidebarIdentity: noop, scheduleTerminalLayoutFit: noop,
        renderList: noop, renderTopbar: noop, scheduleActiveEditorFocus: noop,
        hideSelectionActions: noop, updateTerminalFindMatches: noop, clearSessionAttention: noop,
        getProjectState: () => ({}), stopHistoryRefresh: noop, cancelHistoryBackgroundLoad: noop,
        cancelFilteredHistoryContinuation: noop, titlePresentation: s => ({text: s?.title || "", spinning: !!s?.processing}),
        touchMobileLayoutEnabled: () => false,
        linkHistoryFileReferences: noop, keepTranscriptFocus: value => value,
        applyMainLayout() {
          this.$("history-area").classList.toggle("hidden", !this.historyOpen || this.activeFileKey !== null);
          this.syncHistoryTranscriptStyle();
          this.updateHistoryThinkingIndicator();
        },
        rememberRecentlyOpenedTerminal: () => assertNoWrite(),
        clearUnreadForSelection: () => assertNoWrite(),
        historyPendingPrompts: new Map(), historyLiveTurnsBySession: new Map(), historyPendingPromptSequence: 0,
        historyFilters: {}, historyEditsCollapsed: true, historyScrollBySession: new Map(),
        sessionModelById: new Map(), historyHasMoreBySession: new Map(), renderHistoryModel: noop,
        historyThinkingExpandedItems: new Set(), sessionActivityById: new Map(),
        historyRevisions: new Map(), historyOlderTurnsBySession: new Map(), historyBeforeBySession: new Map(),
        historyCommandResultsBySession: new Map(),
        schedulePendingHistorySearchReveal: noop, finishInitialPageContentLoading: noop,
        copyTextToClipboard: text => { win.copiedTurn = text; },
        clearActiveFileGitHunks: noop, hideFileUnavailable: noop, hideMediaFileView: noop, syncMarkdownFileView: noop,
        pushNav: () => assertNoWrite(),
        renderHistoryPendingPromptState: noop,
        fillModelSuggestionList: noop, agentModelSuggestions: async () => [{id: "model", efforts: ["high"]}],
        modelNameWithEffort: model => model,
        agentPermissions: () => [{value: "workspace-write", label: "Write"}],
        agentSpecs: {codex: {is_agent: true}, claude: {is_agent: true}},
        agentSpec: () => ({is_agent: true, supports_disable_effects: true}),
        applySessionStatus: noop,
      });
      function assertNoWrite() { throw new Error("Unexpected native selection or draft write"); }
      win.pendingUploads = [];
      app.uploadFiles = () => {
        const result = Promise.withResolvers();
        win.pendingUploads.push(result.resolve);
        return result.promise;
      };
      win.WebSocket = class {
        constructor(url) { win.connections.push(url); this.readyState = 0; }
        close() {}
      };
      win.fetch = async (path, options) => {
        const body = JSON.parse(options.body);
        const url = new URL(path, location.href);
        if (url.pathname === "/api/at/sessions/legacy-prompt") {
          win.legacySends.push({project: url.searchParams.get("project"), body});
          const reply = win.legacyReplies.get(body.text);
          if (reply) return reply.promise;
          return new Response(JSON.stringify({delivery: "confirmed", prompt_submitted: true}));
        }
        if (url.pathname === "/api/at/sessions") {
          const project = new URL(path, location.href).searchParams.get("project");
          const result = await win.AT.api.call({...win.AT, project}, "sessions", {method: options.method, body});
          if (body.first_message && result.opening_message_accepted) win.openingPrompts.push(body.first_message);
          return new Response(JSON.stringify(result));
        }
        win.deliveries.push({path, body});
        if (win.promptReplies.has(body.text)) return win.promptReplies.get(body.text).promise;
        const status = win.bootstrapBusy ? 425 : 200;
        return new Response(JSON.stringify({prompt_submitted: status === 200,
          delivery: win.unconfirmed ? "unconfirmed" : "confirmed"}), {status});
      };

      const blank = id => ({id, coordinator: true, role: "task", state: "unbound", fresh: true, launchable: true, assigned: false, session: null, binding: null, history: [],
        catalog: {codex: [{id: "model", efforts: ["high"]}]}});
      win.bound = (id, sid, state = "running", coordinator = true) => ({
        ...blank(id), session: {session_id: sid, title: id, agent_kind: "codex", project: win.AT.project, worktree_id: "root",
          running: state === "running", dormant: state === "dormant", processing: false},
        binding: coordinator ? sid : null, state, fresh: false, launchable: false, assigned: coordinator, coordinator, role: coordinator ? "task" : "code",
        lifecycle: coordinator ? {token: `lifecycle-${sid}`, backend:"desktop", provider:"codex", title:id,
          restart_reason:"", renew_reason:"", retirement_pending:false} : null,
      });
      win.AT = {
        app, project: "alpha", selected: null, items: [],
        item() { return win.taskItems.get(this.project + ":" + this.selected) || {title: this.selected}; },
        select(id) {
          if (this.app.activeFileKey != null) this.sessions.returnFromFile();
          this.selected = id;
          dispatchEvent(new CustomEvent("at:select", {detail: this}));
        },
        async api(path, options) {
          const request = {path, options, project: this.project};
          win.requests.push(request);
          const id = options?.body.id || new URL(path, location.href).searchParams.get("id");
          const key = this.project + ":" + id;
          const delayed = win.delays.get(key + ":" + (options ? "post" : path.split("?")[0]));
          if (delayed) return delayed.promise;
          if (path.startsWith("sessions/history")) {
            const params = new URL(path, location.href).searchParams;
            const resolver = win.legacyPages.get(params.get("key"));
            if (resolver) return resolver(params);
            if (new URL(path, location.href).searchParams.has("before")) {
              return {turns: [{role: "assistant", text: "Older scoped transcript"}], before: null, has_more: false};
            }
            return {turns: [
              {role: "user", text: "Saved prompt"},
              {role: "assistant", text: "Scoped closed transcript"},
              {role: "assistant", kind: "edit", text: "Saved edit"},
            ], before: 42, has_more: true};
          }
          if (options) {
            const action = options.body.action;
            const prior = win.responses.get(key);
            if (action === "play" && prior?.state === "dormant") prior.state = "running";
            const payload = prior?.lifecycle?.backend === "standalone" ? prior :
              action === "play" && prior?.binding ? win.bound(id, prior.binding)
              : action === "restart" ? prior : win.bound(id, action + "-" + key);
            if (options.body.first_message) payload.opening_message_accepted = true;
            win.responses.set(key, payload);
            return payload;
          }
          return win.responses.get(key) || blank(id);
        },
      };
      app.activate = function (id, options) {
        win.activations.push({id, options});
        return N.activate.call(this, id, options);
      };
      app.confirmRestartDialog = N.confirmRestartDialog.bind(app);
      app.$("restart-modal").addEventListener("submit", event => {
        event.preventDefault();
        void app.confirmRestartDialog();
      });
      win.bindFixtureComposer.call(app);
      app.initHistoryFilters();
      dispatchEvent(new CustomEvent("at:ready", {detail: win.AT}));
    });
  }

  async checkDelegatedDomainRow(page) {
    await page.addStyleTag({content: source("at_sidebar.css")});
    await page.addScriptTag({content: source("at_sidebar.js")});
    await page.evaluate(() => {
      const host = document.createElement("div");
      host.style.flex = "0 0 320px";
      const root = document.createElement("div");
      host.append(root);
      document.body.append(host);
      AT.mountSidebar = () => root;
      AT.preferences = {order: []};
      AT.domains = ["example"];
      AT.items = [
        {id:"parent", parent_id:null, status:"active", title:"Parent task", extra:{kind:"task", interactive:true}},
        {id:"parent/worker", parent_id:"parent", status:"active", title:"Delegated worker",
          extra:{kind:"domain", owner:"example", interactive:false, agent_terminal:"worker-terminal", agent_kind:"claude"}},
      ];
      for (const item of AT.items) taskItems.set("alpha:" + item.id, item);
      const snapshot = bound("parent/worker", "worker-terminal", "running", false);
      snapshot.role = "domain";
      snapshot.chat = false;
      snapshot.session.agent_kind = "claude";
      responses.set("alpha:parent/worker", snapshot);
      dispatchEvent(new CustomEvent("at:ready", {detail: AT}));
      AT.sidebar.expanded.add("parent");
      AT.sidebar.render();
    });
    await page.locator('[data-task-id="parent/worker"] .at-task-title').click();
    await page.waitForFunction(() => app.activeId === "worker-terminal");
    assert.equal(await page.evaluate(() => activations.some(item => item.id === "worker-terminal" && item.options.history === false)), true);
    await page.evaluate(() => {
      app.historyOpen = true;
      app.applyMainLayout();
      app.applyHistoryTurns("worker-terminal", [
        {role:"user", text:"Delegated fixture request"},
        {role:"assistant", text:"Delegated fixture response"},
      ]);
    });
    await page.getByText("Delegated fixture response").waitFor();
    assert.equal(await page.locator(".at-history-title-row .at-role-icon[data-role='domain'] svg").count(), 1);
    assert.equal(await page.locator(".at-history-domain").textContent(), "example ·");
    await page.screenshot({path:"/Volumes/T1/data/trash/agentoon-integration2/ui-polishes/worker-view-delegated-row.png"});
  }

  async check(page) {
    const prompt = page.locator("#history-prompt");
    await page.evaluate(() => {
      app.applyNavState({kind: "term", id: "foreign"});
      taskItems.set("alpha:left/leaf", {title: "Left", summary: "Original description", notes: "## Full requirements\n\n- Raw **Markdown**"});
      taskItems.set("alpha:right/leaf", {title: "Right", summary: "**Fallback description**", notes: " \n "});
      AT.select("left/leaf");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "left/leaf");
    assert.equal(await prompt.inputValue(), "## Full requirements\n\n- Raw **Markdown**");
    assert.equal(await page.locator("#history-body").textContent(), "");
    assert.equal(await page.getByRole("button", {name: "Play", exact: true}).count(), 0);
    await page.evaluate(() => AT.sessions.play("left/leaf"));
    assert.equal(await prompt.evaluate(node => node === document.activeElement), true);
    await prompt.fill("origin draft\n\n- edited line");
    await page.evaluate(() => {
      const item = new DataTransfer();
      item.items.add(new File(["fixture"], "sample.png", {type: "image/png"}));
      const input = app.$("history-prompt");
      input.setSelectionRange(input.value.length, input.value.length);
      input.dispatchEvent(new ClipboardEvent("paste", {clipboardData: item, bubbles: true, cancelable: true}));
      AT.select("right/leaf");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "right/leaf");
    assert.equal(await prompt.inputValue(), "**Fallback description**");
    await prompt.fill("right draft");
    await page.evaluate(() => pendingUploads.shift()(["/fixture/image.png"]));
    assert.equal(await prompt.inputValue(), "right draft");
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), 0);
    assert.equal(await page.evaluate(() => connections.length), 0);
    assert.equal(await page.evaluate(() => app.activeId), null);
    await page.evaluate(() => AT.select("left/leaf"));
    await page.waitForFunction(() => app.$("history-prompt").value === "origin draft\n\n- edited line /fixture/image.png ");

    await page.locator("#at-launch-model").selectOption("model");
    await page.evaluate(() => delays.set("alpha:left/leaf:post", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => requests.filter(r => r.options).length === 1);
    await prompt.fill("New typing while opening is pending");
    await page.evaluate(() => {
      AT.select("right/leaf");
      const staged = {...bound("left/leaf", "coordinator-left"), opening_message_accepted: true};
      responses.set("alpha:left/leaf", staged);
      delays.get("alpha:left/leaf:post").resolve(staged);
      delays.delete("alpha:left/leaf:post");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "right/leaf");
    assert.equal(await prompt.inputValue(), "right draft");
    assert.equal(await page.evaluate(() => deliveries.length), 0);
    await page.evaluate(() => AT.select("left/leaf"));
    await page.waitForFunction(() => AT.sessions.sid === "coordinator-left");
    assert.equal(await prompt.inputValue(), "New typing while opening is pending");
    assert.deepEqual(await page.evaluate(() => openingPrompts), ["origin draft\n\n- edited line /fixture/image.png "]);
    assert.equal(await page.evaluate(() => deliveries.length), 0);
    assert.equal(await page.evaluate(() => activations.at(-1).options.startDormant), false);

    await prompt.fill("native queue");
    await page.evaluate(() => { bootstrapBusy = false; app.processingStates.set("coordinator-left", true); });
    await prompt.press("Control+Shift+Enter");
    await prompt.press("Control+Shift+Enter");
    assert.equal(await page.evaluate(() => app.sessionInteractionState("coordinator-left").promptQueue.length), 1);
    assert.equal(await prompt.inputValue(), "native queue");
    assert.equal(await page.evaluate(() => deliveries.length), 0);
    await prompt.fill("new native draft");
    await page.evaluate(() => {
      app.processingStates.set("coordinator-left", false);
      app.historyPendingProcessing.clear();
      app.dispatchNextMarkdownPrompt(AT.sessions.composer());
    });
    await page.waitForFunction(() => deliveries.length === 1);
    await page.waitForFunction(() => app.sessionInteractionState("coordinator-left").promptQueue.length === 0);
    assert.equal(await prompt.inputValue(), "new native draft");
    await prompt.fill("keep after uncertain delivery");
    await page.evaluate(() => { unconfirmed = true; });
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => app.$("history-prompt").value === "" &&
      AT.sessions.notice.textContent.includes("uncertain"));

    await prompt.fill("later draft");
    await page.evaluate(() => AT.sessions.openRestart("left/leaf"));
    await page.locator("#restart-modal").waitFor({state: "visible"});
    assert.equal(await page.locator("#restart-modal-additional-args").isVisible(), false);
    await page.locator("#restart-modal-model").fill("better medium");
    await page.locator("#restart-modal-confirm").click();
    await page.locator("#restart-modal").waitFor({state: "hidden"});
    assert.deepEqual(await page.evaluate(() => requests.filter(r => r.options).at(-1).options.body), {
      id: "left/leaf", action: "restart", expected_session_id: "coordinator-left", model: "codex:better",
      effort: "medium", disable_effects: false, lifecycle_token: "lifecycle-coordinator-left",
    });
    assert.equal(await prompt.inputValue(), "later draft");
    await page.evaluate(() => AT.sessions.renew("left/leaf", AT.sessions.snapshot));
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), 2);
    assert.equal(await prompt.inputValue(), "later draft");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => AT.sessions.sid === "renew-alpha:left/leaf");
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).at(-1).options.body.action), "renew");
    await prompt.fill("later draft");

    await page.evaluate(() => {
      const snapshot = bound("left/leaf", "renew-alpha:left/leaf");
      snapshot.history = [{key: "opaque", title: "Previous generation"}];
      responses.set("alpha:left/leaf", snapshot);
      return AT.sessions.read();
    });
    const socketsBeforeHistory = await page.evaluate(() => connections.length);
    await page.evaluate(() => AT.sessions.openHistory(AT.sessions.snapshot.history[0]));
    await page.getByText("Scoped closed transcript").waitFor();
    assert.equal(await page.evaluate(() => connections.length), socketsBeforeHistory);
    assert.equal(await prompt.isVisible(), false);
    assert.equal(await page.locator("#attach-btn").isDisabled(), true);
    assert.equal(await page.evaluate(() => app.sendHistoryPrompt()), undefined);
    assert.equal(await page.getByRole("button", {name: "Back to task"}).count(), 0);
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");
    await page.locator("#history-filter-toggle").click();
    await page.locator("#history-filter-hide-prompts").check();
    assert.equal(await page.getByText("Saved prompt").count(), 0);
    assert.equal(await page.getByText("Scoped closed transcript").isVisible(), true);
    await page.locator("#history-filter-expand-code").check();
    assert.equal(await page.locator(".history-event.edit").evaluate(node => node.open), true);
    await page.evaluate(() => app.loadOlderHistory());
    assert.equal(await page.getByText("Older scoped transcript").isVisible(), true);
    await page.evaluate(() => AT.sessions.play("left/leaf"));
    assert.equal(await prompt.inputValue(), "later draft");
    assert.equal(await prompt.evaluate(node => node === document.activeElement), true);
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");
    await page.evaluate(() => {
      app.activeFileKey = "fixture-file";
      AT.select("left/leaf");
    });
    await page.waitForFunction(() => AT.sessions.sid === "renew-alpha:left/leaf");
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");

    await page.evaluate(() => {
      delays.set("alpha:late:sessions", Promise.withResolvers());
      AT.select("late");
      AT.select("right/leaf");
      delays.get("alpha:late:sessions").resolve(bound("late", "late-native"));
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "right/leaf");
    assert.equal(await prompt.inputValue(), "right draft");
    assert.ok(!(await page.evaluate(() => activations.some(({id}) => id === "late-native"))));

    const seen = await page.evaluate(() => connections.length);
    await page.evaluate(() => {
      const dormant = bound("sleep", "never-connect", "dormant");
      dormant.current_history = {key: "opaque", title: "Stopped transcript"};
      responses.set("alpha:sleep", dormant);
      AT.select("sleep");
    });
    await page.getByText("Scoped closed transcript").waitFor();
    assert.equal(await page.evaluate(() => connections.length), seen);
    const previousPosts = await page.evaluate(() => requests.filter(r => r.options).length);
    await page.evaluate(() => AT.sessions.play("sleep"));
    assert.equal(await prompt.evaluate(node => node === document.activeElement), true);
    assert.equal(await prompt.inputValue(), "");
    await prompt.press("Control+Enter");
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), previousPosts);
    await prompt.fill("Resume here");
    await page.evaluate(() => { unconfirmed = false; });
    await prompt.press("Control+Shift+Enter");
    await page.waitForFunction(() => AT.sessions.snapshot?.state === "running" &&
      deliveries.some(call => call.body.text === "Resume here"));
    assert.equal(await page.evaluate(() => AT.sessions.sid), "never-connect");
    assert.equal(await page.evaluate(() => deliveries.filter(call => call.body.text === "Resume here").length), 1);
    await page.waitForFunction(() => app.$("history-prompt").value === "");

    const countsBeforeWorker = await page.evaluate(() => [requests.filter(r => r.options).length, deliveries.length]);
    await page.evaluate(() => {
      responses.set("alpha:worker", bound("worker", "worker-native", "running", false));
      return AT.sessions.play("worker");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "worker");
    assert.equal(await prompt.isVisible(), false);
    assert.equal(await page.locator("#attach-btn").isDisabled(), true);
    assert.deepEqual(await page.evaluate(() => [requests.filter(r => r.options).length, deliveries.length]), countsBeforeWorker);
    const wsPaths = await page.evaluate(() => connections);
    assert.ok(wsPaths.every(path => path.includes("/ws/transcript/")));
    await page.evaluate(() => {
      AT.project = app.projectSlug = "beta";
      AT.select("right/leaf");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "right/leaf");
    assert.equal(await prompt.inputValue(), "");
    await prompt.fill("kept after launch error");
    await page.evaluate(() => {
      delays.set("beta:right/leaf:post", Promise.withResolvers());
      app.sendHistoryPrompt();
    });
    await page.waitForFunction(() => requests.some(r => r.project === "beta" && r.options));
    await page.evaluate(() => {
      delays.get("beta:right/leaf:post").reject(new Error("fixture launch failed"));
      delays.delete("beta:right/leaf:post");
    });
    await page.getByText(/fixture launch failed/).waitFor();
    assert.equal(await prompt.inputValue(), "kept after launch error");
    assert.equal(await page.evaluate(() => deliveries.length), 3);

    await page.evaluate(() => {
      const historyOnly = {id: "closed", state: "closed", coordinator: true, role: "task",
        binding: "closed-id", session: null, history: [{key: "never-shown", title: "Closed generation"}]};
      responses.set("beta:closed", historyOnly);
      delays.set("beta:closed:sessions/history", Promise.withResolvers());
      AT.select("closed");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "closed");
    await page.evaluate(() => { void AT.sessions.openHistory(AT.sessions.snapshot.history[0]); });
    await page.waitForFunction(() => !!AT.sessions.entry?.historyRead);
    await page.evaluate(() => {
      AT.select("right/leaf");
      delays.get("beta:closed:sessions/history").resolve({turns: [{role: "assistant", text: "OLD SECRET"}]});
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "right/leaf");
    assert.equal(await page.getByText("OLD SECRET").count(), 0);
    assert.equal(await prompt.inputValue(), "kept after launch error");
    await page.evaluate(() => {
      delays.set("beta:right/leaf:post", Promise.withResolvers());
      app.sendHistoryPrompt();
    });
    await page.waitForFunction(() => requests.filter(r => r.project === "beta" && r.options).length === 2);
    await page.evaluate(() => {
      AT.project = app.projectSlug = "alpha";
      AT.select("right/leaf");
      const response = {...bound("right/leaf", "beta-coordinator"), opening_message_accepted: true};
      response.session.project = "beta";
      responses.set("beta:right/leaf", response);
      delays.get("beta:right/leaf:post").resolve(response);
      delays.delete("beta:right/leaf:post");
      unconfirmed = false;
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.state === "unbound" &&
      app.$("history-prompt").value === "right draft");
    assert.equal(await page.evaluate(() => deliveries.length), 3);
    await page.evaluate(() => { AT.project = app.projectSlug = "beta"; AT.select("right/leaf"); });
    await page.waitForFunction(() => AT.sessions.sid === "beta-coordinator");
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await page.evaluate(() => deliveries.length), 3);
    assert.equal(await page.evaluate(() => openingPrompts.at(-1)), "kept after launch error");
  }

  async checkDelayedBootstrapRefusal(page) {
    const prompt = page.locator("#history-prompt");
    await page.evaluate(() => {
      AT.project = app.projectSlug = "alpha";
      responses.set("alpha:left/leaf", bound("left/leaf", "delayed-origin"));
      const other = bound("right/leaf", "delayed-other");
      other.session.project = "beta";
      responses.set("beta:right/leaf", other);
      AT.select("left/leaf");
      promptReplies.set("unsent original", Promise.withResolvers());
    });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-origin");
    await prompt.fill("unsent original");
    const before = await page.evaluate(() => deliveries.length);
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => deliveries.at(-1)?.body.text === "unsent original");
    assert.equal(await prompt.inputValue(), "");
    await prompt.fill("new origin typing");
    await page.evaluate(() => { AT.project = app.projectSlug = "beta"; AT.select("right/leaf"); });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-other");
    await prompt.fill("other task draft");
    await page.evaluate(() => promptReplies.get("unsent original").resolve(new Response(null, {status: 425})));
    await page.waitForFunction(() => !app.sessionInteractionState("delayed-origin").promptApiSubmitting);
    assert.equal(await prompt.inputValue(), "other task draft");
    assert.equal(await page.evaluate(() => app.activeId), "delayed-other");
    assert.equal(await page.evaluate(() =>
      localStorage.getItem("termdeck.transcript-pending-prompts.v1.alpha.delayed-origin")), null);
    await page.evaluate(() => { AT.project = app.projectSlug = "alpha"; AT.select("left/leaf"); });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-origin");
    assert.equal(await prompt.inputValue(), "unsent original\n\nnew origin typing");
    assert.equal(await page.evaluate(() => deliveries.length), before + 1);
    assert.equal(await page.evaluate(() => app.sessionInteractionState("delayed-origin").promptQueue.length), 0);
    assert.equal(await page.evaluate(() => app.sessionInteractionState("delayed-other").promptQueue.length), 0);

    await page.evaluate(() => promptReplies.set("unsent before renewal", Promise.withResolvers()));
    await prompt.fill("unsent before renewal");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => deliveries.at(-1)?.body.text === "unsent before renewal");
    await prompt.fill("renewed draft");
    await page.evaluate(() => {
      responses.set("alpha:left/leaf", bound("left/leaf", "delayed-renewed"));
      return AT.sessions.read();
    });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-renewed");
    await page.evaluate(() => promptReplies.get("unsent before renewal").resolve(new Response(null, {status: 425})));
    await page.waitForFunction(() => !app.sessionInteractionState("delayed-origin").promptApiSubmitting);
    assert.equal(await prompt.inputValue(), "renewed draft");
    await prompt.fill("more typing on renewed draft");
    await page.evaluate(() => { AT.project = app.projectSlug = "beta"; AT.select("right/leaf"); });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-other");
    assert.equal(await prompt.inputValue(), "other task draft");
    await page.evaluate(() => { AT.project = app.projectSlug = "alpha"; AT.select("left/leaf"); });
    await page.waitForFunction(() => AT.sessions.sid === "delayed-renewed");
    assert.equal(await prompt.inputValue(), "unsent before renewal\n\nmore typing on renewed draft");
    assert.equal(await page.evaluate(() => deliveries.length), before + 2);
    assert.equal(await page.evaluate(() => app.sessionInteractionState("delayed-renewed").promptQueue.length), 0);
  }


  async checkSeedAndBlank(page, reload) {
    const prompt = page.locator("#history-prompt");
    await page.evaluate(() => {
      taskItems.set("alpha:blank-fixture", {title: "Blank task", notes: "- Raw **requirements**\n\nSecond line", summary: "fallback"});
      AT.select("blank-fixture");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "blank-fixture");
    assert.equal(await prompt.inputValue(), reload ? "" : "- Raw **requirements**\n\nSecond line");
    assert.equal(await page.locator("#history-body").textContent(), "");
    assert.equal(await page.locator("#history-send").isVisible(), true);
    for (const name of ["Provider", "Model", "Reasoning effort"]) {
      const select = page.getByRole("combobox", {name, exact: true});
      assert.equal(await select.isVisible(), true);
      const box = await select.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= page.viewportSize().width, JSON.stringify({name, box, viewport: page.viewportSize()}));
    }
    await page.evaluate(() => AT.sessions.play("blank-fixture"));
    assert.equal(await prompt.evaluate(node => node === document.activeElement), true);
    if (!reload) {
      await prompt.fill("A multiline\nworking draft");
      await prompt.evaluate(node => node.setSelectionRange(2, 10));
      await page.evaluate(() => AT.sessions.read());
      assert.deepEqual(await prompt.evaluate(node => [node.selectionStart, node.selectionEnd]), [2, 10]);
      await prompt.fill("");
      await page.evaluate(() => AT.select("another-blank"));
      await page.waitForFunction(() => AT.sessions.snapshot?.id === "another-blank");
      await page.evaluate(() => AT.select("blank-fixture"));
      await page.waitForFunction(() => AT.sessions.snapshot?.id === "blank-fixture");
      assert.equal(await prompt.inputValue(), "");
      assert.equal(await page.evaluate(() => localStorage.getItem("agentoon.draft.alpha.blank-fixture")), "");
    }
    const postsBefore = await page.evaluate(() => requests.filter(r => r.options).length);
    await prompt.press("Control+Enter");
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), postsBefore);
  }


  async checkStartedHistory(page, reload = false) {
    const prompt = page.locator("#history-prompt");
    const body = page.locator("#history-body");
    await page.evaluate(({reload}) => {
      AT.project = app.projectSlug = "alpha";
      app.historyFilters = {};
      app.updateHistoryFilterControls();
      const template = "**Original template**";
      for (const id of ["legacy-open", "legacy-closed", "local-auto", "local-edited", "local-empty", "tracked-seed"]) {
        taskItems.set("alpha:" + id, {title: id, notes: template, summary: ""});
      }
      if (!reload) {
        localStorage.setItem("agentoon.draft.alpha.legacy-open", template);
        localStorage.setItem("agentoon.draft.alpha.local-auto", template);
        localStorage.setItem("agentoon.draft.alpha.local-edited", "User **edited** text");
        localStorage.setItem("agentoon.draft.alpha.local-empty", "");
      }
      const legacy = (id, pollable) => ({id, coordinator: true, role: "task", state: "legacy",
        fresh: false, assigned: true, launchable: false, session: null, binding: null, history: [],
        legacy_history: {key: id, title: id, provider: "codex", pollable}});
      responses.set("alpha:legacy-open", legacy("legacy-open", true));
      responses.set("alpha:legacy-closed", legacy("legacy-closed", false));
      window.legacyNewer = [];
      const base = [{role:"user", text:"Older editable prompt"},
        {role:"assistant", kind:"edit", text:"Expandable edit"},
        ...Array.from({length: 40}, (_, i) => ({role: "assistant", text: "Open source initial " + i}))];
      legacyPages.set("legacy-open", params => {
        if (params.has("before")) return {turns: [{role: "assistant", text: "Older page retained"}],
          source_epoch: "fixture-epoch", before: null, has_more: false};
        if (params.has("after")) {
          if (window.holdLegacy) return window.holdLegacy.promise;
          if (window.legacyFailure) throw new Error(window.legacyFailure);
          const start = Number(params.get("after")) - 95;
          return {turns: legacyNewer.slice(start), source_epoch: "fixture-epoch", end_cursor: 95 + legacyNewer.length};
        }
        return {turns: base, source_epoch: "fixture-epoch", end_cursor: 95, before: 38, has_more: true};
      });
      legacyPages.set("legacy-closed", () => ({turns: [{role: "assistant", text: "Source closed history"}],
        source_epoch: "fixture-closed", end_cursor: 50, before: null, has_more: false}));
      for (const id of ["local-auto", "local-edited", "local-empty"]) {
        responses.set("alpha:" + id, bound(id, id + "-coordinator"));
      }
      AT.select("legacy-open");
    }, {reload});
    await body.getByText("Open source initial 0", {exact: true}).waitFor();
    assert.equal(await page.evaluate(() => app.activeId), null);
    assert.equal(await prompt.isVisible(), false);
    assert.equal(await page.evaluate(() => localStorage.getItem("agentoon.draft.alpha.legacy-open")), "**Original template**");
    const socketCount = await page.evaluate(() => connections.length);
    const postCount = await page.evaluate(() => [requests.filter(r => r.options).length, deliveries.length]);
    await page.evaluate(() => AT.sessions.play("legacy-open"));
    assert.equal(await prompt.isVisible(), false);
    await page.evaluate(() => AT.sessions.readHistory());
    await body.getByText("Older page retained").waitFor();
    await page.evaluate(() => {
      const body = app.$("history-body");
      window.retainedTurn = body.querySelector(".turn.assistant");
      window.retainedEdit = body.querySelector(".history-event.edit");
      retainedEdit.open = true;
      body.scrollTop = 130;
      window.readerPosition = body.scrollTop;
    });
    await page.evaluate(() => AT.sessions.readHistory("tail"));
    assert.equal(await page.evaluate(() => retainedTurn.isConnected && retainedEdit.open), true);
    await page.evaluate(() => {
      legacyNewer.push({role: "assistant", text: "Identical append"}, {role: "assistant", text: "Identical append"});
      fixturePolls[0]();
    });
    await body.getByText("Identical append", {exact:true}).first().waitFor();
    assert.equal(await body.getByText("Identical append", {exact:true}).count(), 2);
    assert.equal(await body.getByText("Older page retained").count(), 1);
    assert.equal(await page.evaluate(() => retainedTurn.isConnected && retainedEdit.open &&
      Math.abs(app.$("history-body").scrollTop - readerPosition) < 2), true);
    await page.evaluate(() => {
      window.legacyFailure = "Transient fixture timeout";
      return AT.sessions.readHistory("tail");
    });
    assert.equal(await body.getByText("Identical append", {exact:true}).count(), 2);
    assert.equal(await page.evaluate(() => retainedTurn.isConnected), true);
    await page.evaluate(() => {
      window.legacyFailure = "";
      window.holdLegacy = Promise.withResolvers();
      void AT.sessions.readHistory("tail");
    });
    await page.waitForFunction(() => !!AT.sessions.entry?.historyRead === true);
    await page.evaluate(() => {
      AT.select("legacy-closed");
      holdLegacy.resolve({turns: [{role: "assistant", text: "Stale open source"}],
        source_epoch: "fixture-epoch", end_cursor: 99});
      window.holdLegacy = null;
    });
    await body.getByText("Source closed history").waitFor();
    assert.equal(await body.getByText("Stale open source").count(), 0);
    assert.equal(await page.evaluate(() => connections.length), socketCount);
    assert.deepEqual(await page.evaluate(() => [requests.filter(r => r.options).length, deliveries.length]), postCount);

    for (const [id, text] of [["local-auto", ""], ["local-edited", "User **edited** text"], ["local-empty", ""]]) {
      await page.evaluate(id => AT.select(id), id);
      await page.waitForFunction(id => AT.sessions.sid === id + "-coordinator", id);
      assert.equal(await prompt.inputValue(), text);
    }
    assert.equal(await page.evaluate(() => localStorage.getItem("agentoon.draft.alpha.local-auto")), "**Original template**");
    assert.equal(await page.evaluate(() => localStorage.getItem("agentoon.draft.alpha.local-empty")), "");
    if (!reload) {
      await page.evaluate(() => AT.select("tracked-seed"));
      await page.waitForFunction(() => AT.sessions.snapshot?.id === "tracked-seed");
      assert.equal(await prompt.inputValue(), "**Original template**");
      await page.evaluate(() => {
        taskItems.get("alpha:tracked-seed").notes = "Requirements updated after seeding";
        responses.set("alpha:tracked-seed", bound("tracked-seed", "tracked-seed-coordinator"));
        return AT.sessions.read();
      });
      assert.equal(await prompt.inputValue(), "");
      assert.equal(await page.evaluate(() => localStorage.getItem("agentoon.draft.alpha.tracked-seed")), "**Original template**");
    }

    await page.evaluate(() => AT.select("legacy-open"));
    await body.getByText("Open source initial 0", {exact: true}).waitFor();
    await page.evaluate(() => {
      window.legacyFailure = "GET history (404): no longer authorized";
      return AT.sessions.readHistory("tail");
    });
    await body.getByText("Open source initial 0", {exact: true}).waitFor({state: "detached"});
    assert.equal(await prompt.isVisible(), false);
    assert.match(await page.locator(".at-session-notice").textContent(), /no longer available/);
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");
  }


  async checkLiveStandaloneComposer(page) {
    const prompt = page.locator("#history-prompt");
    await page.evaluate(() => {
      AT.project = app.projectSlug = "alpha";
      const item = {title: "Linked coordinator", summary: "**Original brief**", notes: "Original requirements"};
      taskItems.set("alpha:bridge-live", item);
      localStorage.setItem("agentoon.draft.alpha.bridge-live", item.notes);
      const snapshot = {id:"bridge-live", state:"legacy", coordinator:true, role:"task", fresh:false, launchable:false,
        assigned:true, session:null, binding:null, history:[], legacy_live:false, legacy_processing:false, busy:false,
        legacy_history:{key:"bridge-opaque", title:"Linked coordinator", provider:"codex", pollable:true}};
      responses.set("alpha:bridge-live", snapshot);
      window.bridgeTimeline = [
        {role:"assistant", text:"Authorized existing transcript"},
        ...Array.from({length:36}, (_, index) => ({role:"assistant", text:`Transcript fixture line ${index}`})),
        {role:"user", text:"Explicit **send**"},
      ];
      window.bridgeCursor = 53;
      window.bridgeEpoch = "bridge-epoch";
      window.userAtBridge = text => bridgeTimeline.push({role:"user", text});
      legacyPages.set("bridge-opaque", (params) => {
        if (params.has("before")) return {turns:[{role:"user", text:"Explicit **send**"}], before:null, has_more:false,
          source_epoch:bridgeEpoch};
        const end_cursor = bridgeCursor + bridgeTimeline.length;
        if (params.has("after")) {
          const after = Number(params.get("after"));
          if (after < bridgeCursor || after > end_cursor) return {reset:true, turns:[], source_epoch:bridgeEpoch};
          return {turns:bridgeTimeline.slice(after - bridgeCursor), end_cursor, source_epoch:bridgeEpoch};
        }
        return {turns:bridgeTimeline.slice(), before:bridgeCursor, has_more:true, end_cursor, source_epoch:bridgeEpoch};
      });
      AT.select("bridge-live");
    });
    await page.getByText("Authorized existing transcript").waitFor();
    assert.equal(await prompt.isVisible(), false);
    const counts = await page.evaluate(() => [connections.length, requests.filter(r => r.options).length, deliveries.length]);
    await page.evaluate(() => {
      responses.get("alpha:bridge-live").legacy_live = true;
      return AT.sessions.read();
    });
    await prompt.waitFor({state:"visible"});
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await page.evaluate(() => app.activeId), null);
    await page.evaluate(() => AT.sessions.play("bridge-live"));
    assert.equal(await prompt.evaluate(node => node === document.activeElement), true);
    assert.equal(await page.evaluate(() => legacySends.length), 0);
    assert.equal(await page.locator("#history-btn").isDisabled(), true);
    await prompt.fill("Text with attachment");
    await page.evaluate(() => {
      const files = new DataTransfer();
      files.items.add(new File(["fixture"], "standalone-image.png", {type:"image/png"}));
      const input = app.$("history-prompt");
      input.setSelectionRange(input.value.length, input.value.length);
      input.dispatchEvent(new ClipboardEvent("paste", {clipboardData:files, bubbles:true, cancelable:true}));
      pendingUploads.shift()(["/fixture/standalone-image.png"]);
    });
    await page.waitForFunction(() => app.$("history-prompt").value.includes("standalone-image.png"));
    await prompt.fill("Explicit **send**");
    await page.evaluate(() => {
      Object.assign(responses.get("alpha:bridge-live"), {busy:true, legacy_processing:true});
      legacyReplies.set("Explicit **send**", Promise.withResolvers());
      return AT.sessions.read();
    });
    const transcript = page.locator("#history-body");
    const pending = transcript.locator(".turn.user[data-outline-key]");
    const uncertain = transcript.locator(".history-pending-delivery");
    const notice = page.locator(".at-session-notice");
    const exactSendRows = pending.filter({hasText:"Explicit send"});
    await page.evaluate(() => {
      const body = app.$("history-body");
      body.style.maxHeight = "270px";
      body.style.overflowY = "auto";
      body.scrollTop = 160;
      window.anchorBeforeSend = {node:body.querySelector(".turn"), top:body.scrollTop};
      window.statusBeforeQueue = app.$("status-name").textContent;
    });
    await page.locator("#history-send").click();
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await exactSendRows.count(), 2);
    assert.equal(await uncertain.count(), 0);
    assert.equal(await notice.textContent(), "");
    assert.equal(await page.evaluate(() => {
      const body = app.$("history-body");
      return body.querySelector(".turn") === anchorBeforeSend.node && body.scrollTop === anchorBeforeSend.top;
    }), true);
    await prompt.fill("New draft while sending");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.length === 1);
    assert.deepEqual(await page.evaluate(() => legacySends[0]), {project:"alpha",
      body:{id:"bridge-live", key:"bridge-opaque", text:"Explicit **send**", queued:false}});
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), counts[1]);
    await page.evaluate(() => legacyReplies.get("Explicit **send**").resolve(
      new Response(JSON.stringify({prompt_submitted:true, delivery:"confirmed"}))));
    await page.waitForFunction(() => !AT.sessions.composer().promptApiSubmitting);
    assert.equal(await notice.textContent(), "");
    assert.equal(await prompt.inputValue(), "New draft while sending");
    assert.equal(await exactSendRows.count(), 2);
    assert.equal(await page.evaluate(() => app.loadOlderHistory()), true);
    assert.equal(await exactSendRows.count(), 3);

    // An identical second send is still pending when history records the first one.
    await prompt.fill("Explicit **send**");
    await page.evaluate(() => legacyReplies.set("Explicit **send**", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.length === 2);
    assert.equal(await exactSendRows.count(), 4);
    await page.evaluate(async () => {
      userAtBridge("Explicit **send**");
      await AT.sessions.readHistory("tail");
    });
    assert.equal(await exactSendRows.count(), 4);
    assert.equal(await exactSendRows.evaluateAll(rows => rows.filter(row => /\|\d+(?:-\d+){3}$/.test(row.dataset.outlineKey)).length), 1);
    await page.evaluate(async () => {
      userAtBridge("Explicit **send**");
      await AT.sessions.readHistory("tail");
      legacyReplies.get("Explicit **send**").resolve(new Response('{"delivery":"unconfirmed"}'));
    });
    await page.waitForFunction(() => !AT.sessions.composer().promptApiSubmitting);
    assert.equal(await exactSendRows.count(), 4);
    assert.equal(await uncertain.count(), 0);
    assert.equal(await notice.textContent(), "");
    assert.equal(await prompt.inputValue(), "");

    await page.evaluate(() => {
      const active = responses.get("alpha:bridge-live");
      Object.assign(active, {busy:true, legacy_processing:true});
      return AT.sessions.read();
    });
    await prompt.fill("Queued once while busy");
    await prompt.press("Control+Shift+Enter");
    await page.locator(".history-queued-editor").waitFor();
    assert.equal(await page.evaluate(() => legacySends.length), 2);
    await page.evaluate(() => {
      const active = responses.get("alpha:bridge-live");
      Object.assign(active, {busy:false, legacy_processing:false});
      legacyReplies.set("Queued once while busy", Promise.withResolvers());
      return AT.sessions.read();
    });
    await page.waitForFunction(() => legacySends.length === 3);
    assert.equal(await pending.filter({hasText:"Queued once while busy"}).count(), 0);
    await page.evaluate(() => legacyReplies.get("Queued once while busy").resolve(new Response("{}", {status:425})));
    await page.waitForFunction(() => !AT.sessions.composer().promptApiSubmitting);
    assert.equal(await page.locator(".history-queued-editor").count(), 1);
    assert.equal(await page.evaluate(() => app.$("status-name").textContent === statusBeforeQueue), true);
    assert.equal(await prompt.inputValue(), "Queued once while busy");
    await page.evaluate(() => {
      legacyReplies.set("Queued once while busy", Promise.withResolvers());
      return AT.sessions.read();
    });
    await page.waitForFunction(() => legacySends.length === 4);
    assert.equal(await pending.filter({hasText:"Queued once while busy"}).count(), 0);
    assert.equal(await notice.textContent(), "");
    await page.evaluate(() => legacyReplies.get("Queued once while busy").resolve(new Response('{"delivery":"unconfirmed"}')));
    await uncertain.getByText("Not confirmed").waitFor();
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await transcript.locator(".history-pending-action").count(), 0);
    await page.evaluate(async () => {
      userAtBridge("Queued once while busy");
      await AT.sessions.readHistory("tail");
    });
    assert.equal(await uncertain.count(), 0);
    assert.equal(await notice.textContent(), "");
    await page.evaluate(() => AT.sessions.read());
    await page.evaluate(() => AT.sessions.read());
    assert.equal(await page.evaluate(() => legacySends.length), 4);
    assert.equal(await page.locator(".history-queued-editor").count(), 0);

    await page.evaluate(() => {
      Object.assign(responses.get("alpha:bridge-live"), {busy:true, legacy_processing:true});
      return AT.sessions.read();
    });
    await prompt.fill("Hold on switch");
    await prompt.press("Control+Shift+Enter");
    await page.locator(".history-queued-editor").waitFor();
    await page.evaluate(() => AT.select("another-blank"));
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "another-blank");
    await page.evaluate(() => {
      Object.assign(responses.get("alpha:bridge-live"), {busy:false, legacy_processing:false});
      AT.select("bridge-live");
    });
    await page.getByText("Authorized existing transcript").waitFor();
    assert.equal(await prompt.inputValue(), "Hold on switch");
    await page.evaluate(() => AT.sessions.read());
    assert.equal(await page.evaluate(() => legacySends.length), 4);

    await prompt.fill("Definite failure restored");
    await page.evaluate(() => legacyReplies.set("Definite failure restored", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    assert.equal(await prompt.inputValue(), "");
    await page.waitForFunction(() => legacySends.length === 5);
    await page.evaluate(() => legacyReplies.get("Definite failure restored").resolve(
      new Response('{"delivery":"failed","prompt_submitted":false}')));
    await notice.getByText(/did not accept/).waitFor();
    assert.equal(await pending.filter({hasText:"Definite failure restored"}).count(), 0);
    assert.equal(await prompt.inputValue(), "Definite failure restored");

    await prompt.fill("Rejected with newer blank");
    await page.evaluate(() => legacyReplies.set("Rejected with newer blank", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.length === 6);
    await prompt.fill("Intermediate draft");
    await prompt.fill("");
    await page.evaluate(() => legacyReplies.get("Rejected with newer blank").resolve(
      new Response('{"detail":"The coordinator could not be verified; no prompt was sent"}', {status:409})));
    await notice.getByText(/could not be verified/).waitFor();
    assert.equal(await prompt.inputValue(), "");
    await notice.getByRole("button", {name:"Recover submitted text"}).click();
    assert.equal(await prompt.inputValue(), "Rejected with newer blank");

    await prompt.fill("Uncertain direct send");
    await page.evaluate(() => legacyReplies.set("Uncertain direct send", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.length === 7);
    assert.equal(await prompt.inputValue(), "");
    await prompt.fill("Draft after send");
    await page.evaluate(() => legacyReplies.get("Uncertain direct send").reject(new Error("network lost")));
    await uncertain.getByText("Not confirmed").waitFor();
    assert.equal(await prompt.inputValue(), "Draft after send");
    await page.evaluate(async () => {
      userAtBridge("Uncertain direct send");
      await AT.sessions.readHistory("tail");
    });
    assert.equal(await pending.filter({hasText:"Uncertain direct send"}).count(), 1);
    assert.equal(await uncertain.count(), 0);
    assert.equal(await notice.textContent(), "");
    assert.equal(await page.evaluate(() => legacySends.length), 7);

    await page.evaluate(() => {
      responses.get("alpha:bridge-live").legacy_live = false;
      return AT.sessions.read();
    });
    assert.equal(await prompt.isVisible(), false);
    await page.getByText("Authorized existing transcript").waitFor();
    assert.deepEqual(await page.evaluate(() => [connections.length, requests.filter(r => r.options).length, deliveries.length]), counts);
  }

  async chooseStandaloneFixture(page, key, authoritative = []) {
    await page.evaluate(({key, authoritative}) => {
      const id = "switch-bridge";
      AT.project = app.projectSlug = "alpha";
      responses.set("alpha:" + id, {id, coordinator:true, role:"task", state:"legacy", assigned:true,
        fresh:false, launchable:false, session:null, binding:null, history:[], legacy_live:true, busy:false,
        legacy_history:{key, title:key, provider:"codex", pollable:true}});
      window.switchTimeline = [{role:"assistant", text:"Current authorized window"},
        ...authoritative.map(text => ({role:"user", text}))];
      window.switchEpoch = "switch-epoch";
      window.switchBase = 20;
      legacyPages.set(key, params => {
        const end_cursor = switchBase + switchTimeline.length;
        if (!params.has("after")) return {turns:switchTimeline.slice(), end_cursor, source_epoch:switchEpoch};
        if (window.nextSwitchTail) {
          const delayed = window.nextSwitchTail;
          window.nextSwitchTail = null;
          return delayed.promise;
        }
        const after = Number(params.get("after"));
        if (after < switchBase || after > end_cursor) return {reset:true, source_epoch:switchEpoch};
        return {turns:switchTimeline.slice(after - switchBase), end_cursor, source_epoch:switchEpoch};
      });
      AT.select(id);
    }, {key, authoritative});
    await page.waitForFunction(key => AT.sessions.entry?.key === key && AT.sessions.entry.loaded, key);
  }

  async checkStandaloneSwitchAndReload(page) {
    const prompt = page.locator("#history-prompt");
    const body = page.locator("#history-body");
    await this.chooseStandaloneFixture(page, "original-generation");
    // Not observed by the browser yet: the fresh preflight cursor must exclude it.
    await page.evaluate(() => switchTimeline.push({role:"user", text:"Same prompt before the baseline"}));
    await prompt.fill("Same prompt before the baseline");
    await page.evaluate(() => legacyReplies.set("Same prompt before the baseline", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.at(-1)?.body.text === "Same prompt before the baseline");
    assert.equal(await body.getByText("Same prompt before the baseline", {exact:true}).count(), 2);
    await page.evaluate(() => {
      window.nextSwitchTail = Promise.withResolvers();
      window.oldTail = nextSwitchTail;
      void AT.sessions.readHistory("tail");
      AT.project = app.projectSlug = "beta";
      AT.select("switch-bridge");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.state === "unbound" && AT.project === "beta");
    await prompt.fill("Other project draft");
    await page.evaluate(() => {
      oldTail.resolve({turns:[{role:"assistant", text:"Old request leakage"}], end_cursor:23, source_epoch:switchEpoch});
    });
    assert.equal(await prompt.inputValue(), "Other project draft");
    assert.equal(await body.textContent(), "");
    await this.chooseStandaloneFixture(page, "replacement-generation", ["Unrelated new prompt"]);
    await page.evaluate(() => legacyReplies.get("Same prompt before the baseline").resolve(
      new Response('{"delivery":"unconfirmed"}')));
    await page.waitForFunction(() => !AT.sessions.legacyViews.get("original-generation").promptApiSubmitting);
    assert.equal(await body.getByText("Same prompt before the baseline", {exact:true}).count(), 0);
    assert.equal(await body.getByText("Old request leakage").count(), 0);
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await page.evaluate(() => legacySends.filter(call => call.body.id === "switch-bridge").length), 1);

    // Return to the old authorized window, then really reload the document in the same tab.
    await this.chooseStandaloneFixture(page, "original-generation", ["Same prompt before the baseline"]);
    await body.getByText("Not confirmed").waitFor();
    await this.install(page);
    await this.chooseStandaloneFixture(page, "original-generation", [
      "Same prompt before the baseline", "Same prompt before the baseline",
    ]);
    assert.equal(await body.getByText("Same prompt before the baseline", {exact:true}).count(), 2);
    assert.equal(await body.getByText("Not confirmed").count(), 0);
    assert.equal(await page.evaluate(() => legacySends.length), 0);

    await prompt.fill("Stay uncertain on an epoch reset");
    await page.evaluate(() => legacyReplies.set("Stay uncertain on an epoch reset", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => legacySends.length === 1);
    await page.evaluate(async () => {
      legacyReplies.get("Stay uncertain on an epoch reset").resolve(new Response('{"delivery":"unconfirmed"}'));
      switchEpoch = "new-epoch";
      switchTimeline.push({role:"user", text:"Stay uncertain on an epoch reset"});
      await AT.sessions.readHistory("tail");
    });
    assert.equal(await body.getByText("Stay uncertain on an epoch reset", {exact:true}).count(), 2);
    await body.getByText("Not confirmed").waitFor();
    assert.equal(await body.getByText("Not confirmed").count(), 1);
    assert.equal(await page.evaluate(() => legacySends.length), 1);
  }

  async checkLifecycleMenu(page) {
    const menu = page.locator("#fixture-lifecycle");
    const modal = page.locator("#restart-modal");
    const restart = menu.getByRole("button", {name:"Restart with settings…"});
    const renew = menu.getByRole("button", {name:"Start fresh…"});
    await this.chooseStandaloneFixture(page, "lifecycle-standalone");
    await page.evaluate(() => {
      window.lifecycleSnapshot = responses.get("alpha:switch-bridge");
      lifecycleSnapshot.lifecycle = {token:"opaque-lifecycle-capability", backend:"standalone",
        provider:"codex", title:"Linked coordinator", restart_reason:"", renew_reason:"", retirement_pending:false};
      window.showLifecycleMenu = id => {
        document.getElementById("fixture-lifecycle")?.remove();
        const menuNode = AT.sessions.menu(id);
        menuNode.id = "fixture-lifecycle";
        document.body.append(menuNode);
      };
      showLifecycleMenu("switch-bridge");
    });
    await restart.waitFor();
    assert.equal(await menu.getByRole("button").count(), 2);
    assert.doesNotMatch(await menu.textContent(), /Recently Closed|No history/);
    assert.equal(await page.evaluate(() => AT.sessions.snapshot.session), null);
    await restart.click();
    await modal.waitFor();
    assert.equal(await page.locator("#restart-modal-session").textContent(), "Linked coordinator");
    assert.equal(await page.locator("#restart-modal-additional-args").isVisible(), false);
    await page.locator("#restart-modal-model").fill("better high");
    await page.locator("#restart-modal-confirm").click();
    await modal.waitFor({state:"hidden"});
    const transitions = async () => await page.evaluate(() => requests.filter(r => r.options).map(r => r.options.body));
    assert.deepEqual((await transitions()).at(-1), {id:"switch-bridge", action:"restart", expected_session_id:null,
      lifecycle_token:"opaque-lifecycle-capability", model:"codex:better", effort:"high", disable_effects:false});
    assert.equal(await page.evaluate(() => app.activeId), null);
    assert.equal(await page.evaluate(() => app.sessions.some(s => s.session_id === "opaque-lifecycle-capability")), false);
    const count = (await transitions()).length;
    await page.evaluate(() => { confirmRenew = false; showLifecycleMenu("switch-bridge"); });
    await renew.click();
    await page.waitForFunction(() => AT.sessions.snapshot?.replacement === "renew");
    assert.equal((await transitions()).length, count);
    await page.locator(".at-session-notice button").click();
    await page.waitForFunction(() => AT.sessions.snapshot?.legacy_history);
    await page.evaluate(() => {
      const stale = {...AT.sessions.snapshot};
      lifecycleSnapshot.lifecycle = {...lifecycleSnapshot.lifecycle, token:"replacement-capability"};
      return AT.sessions.renew("switch-bridge", stale);
    });
    await page.getByText(/agent changed/).waitFor();
    assert.equal((await transitions()).length, count);
    await page.evaluate(() => {
      lifecycleSnapshot.lifecycle = {...lifecycleSnapshot.lifecycle, restart_reason:"Pending task question",
        renew_reason:"Pending task question"};
      showLifecycleMenu("switch-bridge");
    });
    await page.waitForFunction(() => document.querySelector("#fixture-lifecycle button")?.hasAttribute("aria-disabled"));
    assert.equal(await restart.getAttribute("aria-description"), "Pending task question");
    assert.equal(await renew.getAttribute("aria-disabled"), "true");
    await restart.evaluate(node => node.click());
    assert.equal(await modal.isVisible(), false);

    // Busy is only a warning for Restart: it stays enabled and asks before interrupting the work.
    await page.evaluate(() => {
      lifecycleSnapshot.lifecycle = {...lifecycleSnapshot.lifecycle, restart_reason:"",
        restart_warning:"The coordinator is busy or needs attention", renew_reason:"Busy"};
      confirmRenew = false;
      showLifecycleMenu("switch-bridge");
    });
    await page.waitForFunction(() => !document.querySelector("#fixture-lifecycle button")?.hasAttribute("aria-disabled"));
    await restart.click();
    await page.waitForFunction(() => !AT.sessions.transition);
    assert.equal(await modal.isVisible(), false);
    await page.evaluate(() => { confirmRenew = true; showLifecycleMenu("switch-bridge"); });
    await restart.click();
    await modal.waitFor();
    await page.evaluate(() => app.closeRestartDialog());
    await modal.waitFor({state:"hidden"});

    await page.evaluate(() => {
      lifecycleSnapshot.legacy_live = false;
      lifecycleSnapshot.legacy_history.pollable = false;
      lifecycleSnapshot.lifecycle = {...lifecycleSnapshot.lifecycle, restart_reason:"", renew_reason:"",
        fixed_settings:true, closed:true};
      showLifecycleMenu("switch-bridge");
    });
    await page.waitForFunction(() => !document.querySelector("#fixture-lifecycle button")?.hasAttribute("aria-disabled"));
    await restart.click();
    await modal.waitFor();
    assert.equal(await page.locator("#restart-modal-model").isDisabled(), true);
    assert.match(await page.locator("#restart-modal-model-help").textContent(), /saved settings/);
    assert.equal(await page.locator("#restart-modal-disable-effects").isVisible(), false);
    await page.evaluate(() => AT.select("unassigned-lifecycle"));
    await modal.waitFor({state:"hidden"});
    await page.evaluate(() => showLifecycleMenu("unassigned-lifecycle"));
    assert.equal(await menu.getByRole("button").count(), 0);
    await page.evaluate(() => {
      responses.set("alpha:managed-menu", bound("managed-menu", "managed-fixture", "running", false));
      showLifecycleMenu("managed-menu");
    });
    const managedLabels = await menu.getByRole("button").allTextContents();
    assert.ok(managedLabels.includes("Copy session id"));
    assert.ok(!managedLabels.some(label => /Restart with settings|Start fresh|Fork session/.test(label)));
    assert.equal((await transitions()).length, count);
    await page.evaluate(async () => {
      AT.select("switch-bridge");
      await AT.sessions.read();
      confirmRenew = true;
      showLifecycleMenu("switch-bridge");
    });
    await renew.click();
    await page.waitForFunction(() => AT.sessions.snapshot?.replacement === "renew");
    await page.locator("#history-prompt").fill("Inspect the latest changes");
    await page.locator("#history-prompt").press("Control+Enter");
    await page.waitForFunction(() => requests.filter(r => r.options).at(-1)?.options.body.action === "renew");
    assert.deepEqual((await transitions()).at(-1), {id:"switch-bridge", action:"renew", expected_session_id:null,
      lifecycle_token:"replacement-capability", first_message:"Inspect the latest changes"});
    assert.equal(await page.evaluate(() => app.activeId), null);
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");
  }

  async checkThinkingPresentation(page) {
    const area = page.locator("#history-area");
    const body = area.locator("#history-body");
    const banner = area.locator("#history-thinking-banner");
    const duration = banner.locator("#history-thinking-duration");
    const groups = body.locator(".history-event.thinking");
    const start = Math.floor(Date.now() / 1000) - 3720;
    await page.evaluate(started => {
      AT.project = app.projectSlug = "alpha";
      app.historyFilters = {};
      app.updateHistoryFilterControls();
      window.stamp = "2026-12-16T18:00:00Z";
      const op = (offset, kind, text, title) => ({role:"event", kind, text, title,
        timestamp:stamp, history_span:["fixture-stream", offset, offset]});
      window.repeatOp = offset => op(offset, "result", "Repeated output " + "🟠".repeat(2500), "Result");
      window.toolAt = offset => ({...op(offset, "tool", "fixture call", "Tool"), preview:"fixture step " + offset});
      window.thinkingAt = (first, last, count) => ({role:"event", kind:"thinking", text:"",
        operation_count:count, title:`${count} Thinking`, timestamp:stamp, latest:"Tool fixture step " + last,
        items:[{kind:"tool", text:"fixture call", title:"Tool"}], history_span:["fixture-stream", first, last]});
      window.savedThinking = {id:"thinking-link", state:"legacy", role:"task", coordinator:true, assigned:true,
        session:null, binding:null, history:[], legacy_live:true, legacy_processing:true, legacy_processing_since:started,
        busy:true, legacy_history:{key:"thinking-link-key", title:"Linked fixture", pollable:true}};
      const firstGroup = thinkingAt(60, 60, 1);
      window.thinkingBatches = new Map();
      window.thinkingInitial = [firstGroup];
      window.thinkingEpoch = "fixture-epoch";
      responses.set("alpha:thinking-link", savedThinking);
      legacyPages.set("thinking-link-key", params => {
        if (params.has("before")) return {turns:[
          ...Array.from({length:28}, (_, i) => ({role:"assistant", text:`Fixture reading line ${i}`,
            history_span:["fixture-stream", i + 1, i + 1]})),
          thinkingAt(40, 50, 3),
        ], before:null, has_more:false, source_epoch:thinkingEpoch};
        if (params.has("after")) {
          const after = Number(params.get("after"));
          return thinkingBatches.get(after) || {turns:[], end_cursor:after, source_epoch:thinkingEpoch};
        }
        return {turns:thinkingInitial, before:60, has_more:true, end_cursor:70, source_epoch:thinkingEpoch};
      });
      window.pushThinking = (end, turns) => {
        thinkingBatches.set(AT.sessions.entry.end, {turns, end_cursor:end, source_epoch:thinkingEpoch});
        return AT.sessions.readHistory("tail");
      };
      AT.select("thinking-link");
    }, start);
    await groups.first().waitFor();
    assert.equal(await area.evaluate(node => node.classList.contains("transcript-first")), true);
    assert.match(await duration.textContent(), /^Thinking 1h 2m$/);
    assert.equal(await groups.first().evaluate(node => node.open), false);
    assert.equal(await groups.first().evaluate(node => node.classList.contains("active")), true);
    assert.equal(await banner.locator(".session-activity-chip").count(), 0);
    assert.equal(await page.locator("#history-stop").isVisible(), false);
    assert.equal(await page.evaluate(() => app.activeId), null);
    await page.evaluate(() => {
      const group = app.$("history-body").querySelector(".thinking");
      window.thinkingNode = group;
      window.thinkingTitle = group.querySelector(".history-thinking-title");
      window.activeMutations = new MutationObserver(records => { window.thinkingChanges += records.length; });
      window.thinkingChanges = 0;
      activeMutations.observe(group, {attributes:true, attributeFilter:["class"]});
      group.open = true;
      fixturePolls[app.processingTimer - 1]();
    });
    for (let index = 0; index < 8; index++) {
      await page.evaluate(index => {
        const offset = 70 + index * 10;
        const repeat = repeatOp(offset + 1);
        const capped = [...repeat.text];
        const tool = toolAt(offset);
        const pair = {...thinkingAt(offset, offset + 1, 2), latest: `Tool ${tool.preview}`,
          items:[{kind:tool.kind, title:tool.title, text:tool.text},
            {kind:repeat.kind, title:repeat.title, text:capped.slice(0, 400).join("") + "\n… truncated …\n" +
              capped.slice(-1380).join("")}]};
        return pushThinking(offset + 10, [index % 2 ? repeatOp(offset) : pair]);
      }, index);
    }
    assert.equal(await groups.count(), 1);
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "13 ");
    assert.match(await groups.first().locator(".history-thinking-latest").textContent(), /fixture step 130/);
    assert.equal(await groups.first().evaluate(node => node === thinkingNode && node.open &&
      node.querySelector(".history-thinking-title") === thinkingTitle && thinkingChanges === 0), true);
    assert.notEqual(await groups.first().locator(".history-thinking-title").evaluate(node => getComputedStyle(node).animationName), "none");
    assert.equal(await page.evaluate(() => {
      const {turns} = AT.sessions.entry;
      const group = turns[0];
      return group.timestamp === stamp && group.items.length < group.operation_count &&
        group.items.reduce((total, item) => total + [...item.text].length, 0) <= 9000 &&
        group.items.every(item => [...item.text].length <= 1800) &&
        group.items.filter(item => item.kind === "result").length > 1;
    }), true);
    await page.evaluate(() => AT.sessions.readHistory("tail"));
    assert.equal(await groups.first().evaluate(node => node === thinkingNode && thinkingChanges === 0), true);
    await page.evaluate(() => pushThinking(151, [repeatOp(140)]));
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "13 ");
    assert.equal(await page.evaluate(() => AT.sessions.entry.end), 150);
    assert.equal(await page.evaluate(() => app.loadOlderHistory()), true);
    assert.equal(await groups.count(), 1);
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "16 ");
    assert.equal(await groups.first().evaluate(node => node.open && node.classList.contains("active")), true);
    const bullet = body.locator(".turn.assistant .turn-role").first();
    const nativeStyle = await bullet.evaluate(node => {
      const sample = document.createElement("span");
      sample.style.color = "var(--term-blue)";
      node.append(sample);
      const style = getComputedStyle(node, "::before");
      const appearance = [style.content, style.color, getComputedStyle(sample).color,
        getComputedStyle(node.closest(".turn").querySelector(".turn-text")).fontFamily];
      sample.remove();
      return appearance;
    });
    assert.equal(nativeStyle[0], '"•"');
    assert.equal(nativeStyle[1], nativeStyle[2]);
    assert.match(nativeStyle[3], /SF Mono|Menlo/);

    await page.evaluate(async () => {
      const body = app.$("history-body");
      body.style.maxHeight = "330px";
      body.scrollTop = 125;
      window.thinkingScroll = body.scrollTop;
      await pushThinking(220, [
        {role:"user", text:"Fixture prompt boundary"}, thinkingAt(151, 152, 2),
        {role:"assistant", text:"Fixture answer boundary"}, thinkingAt(155, 155, 1),
        {role:"event", kind:"edit", text:"Fixture file edit"}, thinkingAt(160, 161, 2),
        {role:"event", kind:"plan", text:"Fixture plan"}, thinkingAt(164, 165, 2),
        {role:"event", kind:"compaction", title:"Fixture compaction"}, thinkingAt(168, 170, 2),
      ]);
    });
    assert.equal(await groups.count(), 6);
    assert.equal(await groups.first().evaluate(node => node.open && !node.classList.contains("active")), true);
    assert.equal(await body.locator(".history-event.thinking.active").count(), 1);
    assert.equal(await body.evaluate(node => Math.abs(node.scrollTop - thinkingScroll) < 2), true);
    await page.evaluate(() => {
      app.historyFilters.hideThinking = true;
      app.refreshFilteredHistoryView();
    });
    assert.equal(await groups.count(), 0);
    await page.evaluate(() => {
      app.historyFilters.hideThinking = false;
      app.historyFilters.hidePrompts = true;
      app.refreshFilteredHistoryView();
      const body = app.$("history-body");
      body.scrollTop = body.scrollHeight;
      return pushThinking(230, [{role:"user", text:"Hidden later prompt"}]);
    });
    assert.equal(await groups.first().evaluate(node => node.open), true);
    assert.equal(await body.locator(".history-event.thinking.active").count(), 0);
    assert.equal(await body.evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight < 2), true);
    await page.evaluate(() => {
      savedThinking.legacy_processing = false;
      savedThinking.busy = true;
      return AT.sessions.read();
    });
    assert.equal(await banner.isVisible(), false);
    assert.equal(await page.evaluate(() => app.processingTimer), 0);
    assert.equal(await page.locator(".at-session-notice").textContent(), "");
    await page.evaluate(() => {
      Object.assign(savedThinking, {legacy_processing:true, legacy_activity:{subagents:2}});
      return AT.sessions.read();
    });
    assert.equal(await banner.locator(".activity-subagents .session-activity-count").textContent(), "2");
    await page.evaluate(() => {
      app.activeFileKey = "fixture-file";
      app.applyMainLayout();
    });
    assert.equal(await banner.isVisible(), false);
    assert.equal(await banner.locator(".session-activity-chip").count(), 0);
    assert.equal(await page.evaluate(() => app.processingTimer), 0);
    await page.evaluate(() => {
      AT.select("thinking-link");
      savedThinking.legacy_history.pollable = false;
      savedThinking.legacy_live = false;
      return AT.sessions.read();
    });
    assert.equal(await banner.isVisible(), false);
    assert.equal(await page.locator("#history-prompt").isVisible(), false);

    await page.evaluate(started => {
      const snapshot = bound("thinking-native", "thinking-native-id");
      Object.assign(snapshot.session, {processing:true, processing_since:started, activity:{background_jobs:1}});
      responses.set("alpha:thinking-native", snapshot);
      AT.select("thinking-native");
    }, start);
    await page.waitForFunction(() => app.activeId === "thinking-native-id");
    assert.match(await duration.textContent(), /^Thinking 1h 2m$/);
    assert.equal(await banner.locator(".activity-background_jobs .session-activity-count").textContent(), "1");
    await page.evaluate(() => {
      const sid = app.activeId;
      const old = [{role:"assistant", text:"Earlier desktop reply", history_span:["fixture-stream", 25, 25]},
        thinkingAt(40, 50, 3)];
      const live = [thinkingAt(60, 70, 2)];
      app.historyOlderTurnsBySession.set(sid, old);
      app.historyLiveTurnsBySession.set(sid, live);
      app.historyBeforeBySession.set(sid, null);
      app.applyHistoryTurns(sid, app.combineHistoryWindow(sid, live), {preserveScroll:true});
      const body = app.$("history-body");
      window.desktopThinking = body.querySelector(".thinking");
      desktopThinking.open = true;
      const snapshot = {type:"transcript_update", windowed:true, revision:2,
        turns:[thinkingAt(60, 80, 3)]};
      app.applyHistoryStreamMessage(sid, snapshot);
      app.applyHistoryStreamMessage(sid, {...snapshot, turns:[thinkingAt(60, 80, 40)]});
    });
    assert.equal(await groups.count(), 1);
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "6 ");
    assert.equal(await groups.first().evaluate(node => node === desktopThinking && node.open && node.classList.contains("active")), true);
    assert.equal(await body.getByText("Earlier desktop reply").count(), 1);
    await page.evaluate(() => app.applyHistoryStreamMessage(app.activeId, {type:"transcript_update", windowed:true, revision:3,
      turns:[{role:"assistant", text:"Earlier desktop reply", history_span:["fixture-stream", 25, 25]}, thinkingAt(40, 80, 6)]}));
    assert.equal(await body.getByText("Earlier desktop reply").count(), 1);
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "6 ");
    assert.equal(await groups.first().evaluate(node => node.open), true);
    await page.evaluate(() => {
      const sid = app.activeId;
      const deliver = message => app.applyHistoryStreamMessage(sid, message);
      deliver({type:"transcript_snapshot_start", chunks:2, revision:4, latest_first:true});
      const chunk = {type:"transcript_snapshot_chunk", index:1, turns:[thinkingAt(40, 80, 6)]};
      deliver(chunk);
      deliver(chunk);
      deliver({type:"transcript_snapshot_chunk", index:0,
        turns:[{role:"assistant", text:"Earlier desktop reply", history_span:["fixture-stream", 25, 25]}]});
      deliver({type:"transcript_snapshot_end", revision:4});
    });
    assert.equal(await body.getByText("Earlier desktop reply").count(), 1);
    assert.equal(await groups.first().locator(".history-thinking-count").textContent(), "6 ");
    await page.evaluate(() => {
      const snapshot = responses.get("alpha:thinking-native");
      snapshot.session.processing = false;
      return AT.sessions.read();
    });
    assert.equal(await banner.isVisible(), false);
    assert.equal(await banner.locator(".session-activity-chip").count(), 0);
    assert.equal(await body.locator(".history-event.thinking.active").count(), 0);
    assert.equal(await page.evaluate(() => app.processingTimer), 0);
    assert.equal(await page.evaluate(() => legacySends.filter(call => call.body.id.startsWith("thinking")).length), 0);
  }

  async checkBusyUnassignedRecovery(page) {
    await page.evaluate(() => {
      AT.project = app.projectSlug = "alpha";
      taskItems.set("alpha:initial-discovery", {title: "Initial discovery", notes: "", summary: "Integrate agentoon into stock project."});
      responses.set("alpha:initial-discovery", {id:"initial-discovery", coordinator:true, role:"task", fresh:true,
        launchable:false, busy:true, assigned:false, state:"busy", session:null, binding:null, history:[]});
      AT.select("initial-discovery");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.state === "busy");
    const prompt = page.locator("#history-prompt");
    assert.equal(await prompt.isVisible(), false);
    await page.evaluate(() => { responses.delete("alpha:initial-discovery"); return AT.sessions.read(); });
    assert.equal(await prompt.inputValue(), "Integrate agentoon into stock project.");
    const posts = await page.evaluate(() => requests.filter(r => r.options).length);
    await page.evaluate(() => AT.sessions.play("initial-discovery"));
    assert.equal(await page.evaluate(() => requests.filter(r => r.options).length), posts);
    await prompt.fill("Edited discovery opening");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => AT.sessions.sid === "play-alpha:initial-discovery");
    assert.equal(await page.evaluate(() => openingPrompts.filter(text => text === "Edited discovery opening").length), 1);
    assert.equal(await prompt.inputValue(), "");
  }

  async checkCoderTranscript(page) {
    await page.evaluate(() => {
      const plain = {role: "assistant", phase: "final_answer"};
      const turn = (fields, value) => ({...plain, ...fields, text: JSON.stringify(value)});
      window.codeAnswer = "## Changes\n\n- **Verified**\n\n```python\nprint('ok')\n```";
      const minimal = {answer: window.codeAnswer, memory: "Private fixture memory"};
      const richer = {answer: "Saved **worker result**", memory: "Hidden summary",
        memory_updates: [{op:"add", old:null, text:"Hidden correction"}], package_memory: {".":"Hidden package note"}};
      const diff = [{kind:"remove", text:"old"}, {kind:"add", text:"new"}];
      const edit = (timestamp, path) => ({role:"event", kind:"edit", title:"Code edit", expanded:true,
        timestamp, text:"", diff, diff_files:[{path, diff}]});
      window.coderTurns = [
        edit("2026-12-16T20:01:00Z", "fixture.py"),
        turn({}, minimal),
        turn({phase:undefined, final:true}, richer),
        turn({phase:"commentary", final:false}, {answer:"Commentary JSON", memory:"keep"}),
        turn({phase:"commentary", final:true}, {answer:"Contradictory commentary JSON", memory:"keep"}),
        turn({phase:undefined}, {answer:"Unmarked assistant JSON", memory:"keep"}),
        turn({role:"user"}, {answer:"User JSON", memory:"keep"}),
        turn({role:"event", kind:"result", title:"Result"}, {answer:"Tool JSON", memory:"keep"}),
        turn({kind:"result", title:"Result"}, {answer:"Non-prose assistant JSON", memory:"keep"}),
        turn({}, {answer:"Unrelated JSON", memory:"keep", status:"extra field"}),
        turn({}, {answer:"Wrong memory type", memory: []}),
        turn({}, {answer:"Invalid edit array", memory:"keep", memory_updates:[{op:"remove", text:"wrong"}]}),
        turn({}, {answer:"Invalid package map", memory:"keep", package_memory: []}),
        turn({}, {answer:"Only an answer key"}),
        {...plain, text:'{"answer":"Malformed JSON","memory":'},
        turn({}, {answer:"Safe link [example](https://example.test)\n\n<img src=\"https://example.test/image\">",
          memory:"not rendered"}),
        {role:"event", kind:"thinking", title:"Thinking", text:"Thinking stays collapsed"},
        {role:"event", kind:"plan", title:"Plan", plan:[{step:"Plan stays expanded", status:"pending"}]},
      ];
      const worker = (project, id, sid, role = "code") => ({
        ...bound(id, sid, "running", false), role,
        session: {...bound(id, sid, "running", false).session, project, created_at_est:"2026-12-16T15:00:00"},
      });
      responses.set("alpha:coder-live", worker("alpha", "coder-live", "coder-fixture"));
      responses.set("beta:coder-live", worker("beta", "coder-live", "coder-other-project"));
      responses.set("alpha:reader-live", worker("alpha", "reader-live", "reader-fixture", "reader"));
      responses.set("alpha:coder-saved", {id:"coder-saved", role:"code", coordinator:false, state:"closed",
        session:null, binding:null, history:[{key:"code-saved", title:"Saved code worker"},
          {key:"code-previous", title:"Previous code worker"}]});
      legacyPages.set("code-saved", params => params.has("before")
        ? {turns:[edit("2026-12-16T20:00:00Z", "old.py")], before:null, has_more:false}
        : {turns:coderTurns, before:31, has_more:true});
      legacyPages.set("code-previous", () => ({turns:coderTurns, before:null, has_more:false}));
      window.paintCode = (turns = coderTurns, options = {}) =>
        app.applyHistoryTurns(app.activeId, turns, {preserveScroll:true, ...options});
      AT.select("coder-live");
    });
    const body = page.locator("#history-body");
    const edits = body.locator("details.edit");
    const expanded = edit => edit.evaluate(node => node.open);
    await page.waitForFunction(() => app.activeId === "coder-fixture");
    await page.evaluate(() => paintCode());
    assert.equal(await expanded(edits.first()), true);
    assert.equal(await expanded(body.locator("details.thinking")), false);
    assert.equal(await expanded(body.locator("details.plan")), true);
    assert.equal(await body.locator("h2").textContent(), "Changes");
    assert.equal(await body.locator("li strong").textContent(), "Verified");
    assert.match(await body.locator("pre code").textContent(), /print\('ok'\)/);
    assert.equal(await body.getByText("worker result", {exact:true}).count(), 1);
    assert.equal(await body.locator("img").count(), 0);
    assert.equal(await body.getByRole("link", {name:"example"}).getAttribute("href"), "https://example.test");
    const content = await body.textContent();
    assert.doesNotMatch(content, /Private fixture memory|Hidden summary|Hidden correction|Hidden package note/);
    for (const value of ["Commentary JSON", "Contradictory commentary JSON", "Unmarked assistant JSON", "User JSON",
      "Tool JSON", "Non-prose assistant JSON", "Unrelated JSON",
      "Wrong memory type", "Invalid edit array", "Invalid package map", "Only an answer key", "Malformed JSON"]) {
      assert.match(content, new RegExp('"answer":"' + value + '"'));
    }
    await body.locator(".turn.assistant").first().getByRole("button", {name:"Copy response"}).evaluate(node => node.click());
    assert.equal(await page.evaluate(() => copiedTurn), await page.evaluate(() => codeAnswer));
    assert.equal(await page.evaluate(() => app.historyTurns[1].text.includes("Private fixture memory")), true);
    await edits.first().locator("summary").evaluate(node => node.click());
    assert.equal(await expanded(edits.first()), false);
    await page.evaluate(() => { window.liveEdit = app.$("history-body").querySelector("details.edit"); paintCode(); });
    assert.equal(await edits.first().evaluate(node => node === liveEdit && !node.open), true);
    await page.evaluate(() => paintCode([...coderTurns, {role:"assistant", text:"Live append"}]));
    assert.equal(await edits.first().evaluate(node => node === liveEdit && !node.open), true);
    await page.evaluate(() => paintCode([{role:"assistant", text:"Older live page"}, ...coderTurns]));
    assert.equal(await expanded(edits.first()), false);
    await page.locator("#history-filter-toggle").click();
    await page.locator("#history-filter-prompts-only").check();
    assert.equal(await edits.count(), 0);
    await page.locator("#history-filter-prompts-only").uncheck();
    assert.equal(await expanded(edits.first()), false);
    await page.locator("#history-filter-code-only").check();
    assert.equal(await body.locator("pre code").count(), 1);
    await page.locator("#history-filter-code-only").uncheck();
    await page.locator("#history-filter-expand-code").uncheck();
    await page.locator("#history-filter-toggle").click();

    await page.evaluate(() => AT.select("reader-live"));
    await page.waitForFunction(() => app.activeId === "reader-fixture");
    await page.evaluate(() => paintCode(coderTurns.slice(0, 4)));
    assert.equal(await expanded(edits.first()), false);
    assert.match(await body.textContent(), /Private fixture memory/);

    await page.evaluate(() => AT.select("coder-saved"));
    await body.locator("h2").waitFor();
    assert.equal(await expanded(edits.first()), true);
    await edits.first().locator("summary").evaluate(node => node.click());
    assert.equal(await page.evaluate(() => app.loadOlderHistory()), true);
    await edits.nth(1).waitFor();
    assert.equal(await expanded(edits.first()), true);
    assert.equal(await expanded(edits.nth(1)), false);
    await page.locator("#history-filter-toggle").click();
    await page.locator("#history-filter-prompts-only").check();
    assert.equal(await edits.count(), 0);
    await page.locator("#history-filter-prompts-only").uncheck();
    assert.equal(await expanded(edits.nth(1)), false);
    await page.locator("#history-filter-toggle").click();
    await page.evaluate(() => AT.sessions.openHistory(AT.sessions.snapshot.history[1]));
    assert.equal(await expanded(edits.first()), true);
    await page.evaluate(() => AT.sessions.openHistory(AT.sessions.snapshot.history[0]));
    assert.equal(await expanded(edits.first()), false);

    await page.evaluate(() => {
      AT.project = app.projectSlug = "beta";
      AT.select("coder-live");
    });
    await page.waitForFunction(() => app.activeId === "coder-other-project");
    await page.evaluate(() => paintCode());
    assert.equal(await expanded(edits.first()), true);
    await page.evaluate(() => {
      const scratch = document.createElement("div");
      app.agentoonDesktop = false;
      try {
        app.renderHistoryTurns(app.filteredHistoryTurns([coderTurns[1]]), {target:scratch});
        if (!scratch.textContent.includes("Private fixture memory")) throw new Error("Standalone rendering changed");
      } finally { app.agentoonDesktop = true; }
      AT.project = app.projectSlug = "alpha";
      AT.select("coder-live");
    });
    await page.waitForFunction(() => app.activeId === "coder-fixture");
    await page.evaluate(() => paintCode());
    assert.equal(await expanded(edits.first()), false);
    assert.equal(await page.evaluate(() => app.historyEditsCollapsed), true);
    await page.evaluate(() => {
      const next = bound("coder-live", "coder-next-generation", "running", false);
      responses.set("alpha:coder-live", next);
      return AT.sessions.read();
    });
    await page.waitForFunction(() => app.activeId === "coder-next-generation");
    await page.evaluate(() => paintCode());
    assert.equal(await expanded(edits.first()), true);
    assert.equal(await page.evaluate(() => location.search), "?task=left%2Fleaf&focus=left");
  }

}

module.exports = {BrowserFixture};

if (require.main === module) (async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    page.setDefaultTimeout(4500);
    const failures = [];
    page.on("pageerror", error => failures.push(error.stack));
    const fixture = new BrowserFixture();
    try { await fixture.install(page); } catch (error) { throw new Error(failures.join("\n"), {cause: error}); }
    try {
      await fixture.check(page);
      await fixture.checkDelayedBootstrapRefusal(page);
      await fixture.checkSeedAndBlank(page, false);
      await fixture.checkStartedHistory(page);
      await fixture.checkLiveStandaloneComposer(page);
      await fixture.checkBusyUnassignedRecovery(page);
      await fixture.checkCoderTranscript(page);
      await fixture.checkStandaloneSwitchAndReload(page);
      await fixture.checkLifecycleMenu(page);
      await fixture.checkThinkingPresentation(page);
      await fixture.checkDelegatedDomainRow(page);
      const reloaded = await context.newPage();
      reloaded.setDefaultTimeout(4500);
      reloaded.on("pageerror", error => failures.push(error.stack));
      await fixture.install(reloaded);
      await fixture.checkStartedHistory(reloaded, true);
      const mobile = await context.newPage();
      await mobile.setViewportSize({width: 375, height: 800});
      mobile.on("pageerror", error => failures.push(error.stack));
      await fixture.install(mobile);
      await fixture.checkSeedAndBlank(mobile, true);
    } catch (error) {
      const diagnostic = await page.evaluate(() => ({
        snapshot: AT.sessions.snapshot, project: AT.project, request: requests.at(-1),
        status: AT.sessions.notice.textContent, model: AT.sessions.picker.model.value, effort: AT.sessions.picker.effort.value, draft: app.$("history-prompt").value, transition: AT.sessions.transition,
      }));
      throw new Error(failures.join("\n") + "\n" + JSON.stringify(diagnostic), {cause: error});
    }
    assert.deepEqual(failures, []);
    console.log("Desktop request sessions DOM fixture passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
