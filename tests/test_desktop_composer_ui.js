"use strict";

const assert = require("node:assert/strict");
const {mkdirSync, readFileSync} = require("node:fs");
const {join} = require("node:path");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const {BrowserFixture} = require("./test_desktop_sessions_ui.js");

const screenshots = "/Volumes/T1/data/trash/agentoon-integration2/ui-polishes";

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    mkdirSync(screenshots, {recursive: true});
    const page = await browser.newPage({viewport: {width: 1280, height: 800}});
    page.setDefaultTimeout(4500);
    const failures = [];
    page.on("pageerror", error => failures.push(error.stack));
    await new BrowserFixture().install(page);
    await page.addStyleTag({content: readFileSync(join(__dirname, "../termdeck/static/at_core.css"), "utf8")});
    await page.evaluate(() => {
      app.positionHistoryComposerControls();
      app.updateHistoryPromptHelpText();
      app.renderHistoryModel = TermdeckApp.prototype.renderHistoryModel;
      app.agentSpec = () => ({kind: "codex", is_agent: true});
      taskItems.set("alpha:new", {title: "New task", summary: "Opening brief"});
      AT.select("new");
    });
    const prompt = page.locator("#history-prompt");
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "new");
    const footer = await page.evaluate(() => {
      const selectors = ["#history-prompt-history-btn", ".at-launch-picker", "#history-prompt-help-text"];
      return selectors.map(selector => {
        const node = document.querySelector(selector);
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return {top: rect.top, font: style.fontFamily, size: style.fontSize, color: style.color};
      });
    });
    // Launch settings have their own row above the prompt-history button and the key hint, inside the composer.
    assert.ok(footer[1].top < footer[0].top - 2 && Math.abs(footer[0].top - footer[2].top) <= 2);
    assert.ok(await page.evaluate(() => {
      const wrap = document.getElementById("history-prompt-wrap").getBoundingClientRect();
      return [...document.querySelectorAll(".at-launch-picker select")].every(select => {
        const box = select.getBoundingClientRect();
        return box.left >= wrap.left - 1 && box.right <= wrap.right + 1;
      });
    }), "every launch setting is inside the composer");
    assert.deepEqual(footer[1].font, footer[2].font);
    assert.equal(footer[1].size, footer[2].size);
    assert.equal(footer[1].color, footer[2].color);
    await page.screenshot({path: `${screenshots}/composer-footer-unbound.png`});
    await page.evaluate(() => delays.set("alpha:new:post", Promise.withResolvers()));
    await prompt.press("Control+Enter");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => requests.filter(row => row.options?.body.action === "play").length === 1, null, {timeout: 200});
    assert.equal(await prompt.inputValue(), "");
    assert.equal(await page.locator("#history-thinking-banner").isVisible(), true);
    assert.match(await page.locator("#history-body").textContent(), /Opening brief/);
    assert.match(await page.locator(".at-session-notice").textContent(), /Sent — starting agent/);
    await page.screenshot({path: `${screenshots}/composer-pending.png`});
    await prompt.fill("newer typing");
    await page.evaluate(() => {
      const result = {...bound("new", "fixture-session"), opening_message_accepted: true};
      responses.set("alpha:new", result);
      delays.get("alpha:new:post").resolve(result);
      delays.delete("alpha:new:post");
    });
    await page.waitForFunction(() => AT.sessions.sid === "fixture-session" && !AT.sessions.transition);
    assert.equal(await prompt.inputValue(), "newer typing");
    await page.evaluate(() => {
      app.sessionModelById.set("fixture-session", "model high");
      app.renderHistoryMeta();
      TermdeckDialogs.select = async (_message, choices) => choices[0].value;
    });
    assert.equal(await page.locator("#history-model").evaluate(node => node.classList.contains("selectable")), true);
    await page.screenshot({path: `${screenshots}/composer-footer-running.png`});
    await page.locator("#history-model").press("Enter");
    await page.waitForFunction(() => deliveries.some(row => row.path.endsWith("/model")));
    const modelPosts = await page.evaluate(() => deliveries.filter(row => row.path.endsWith("/model")));
    assert.deepEqual(modelPosts.map(row => row.body), [{model_id: "model", reasoning_effort: "high"}]);
    assert.equal(await page.evaluate(() => requests.filter(row => row.options?.body.action === "play").length), 1);
    await page.evaluate(() => { bootstrapBusy = false; promptReplies.set("uncertain prompt", Promise.withResolvers()); });
    await prompt.fill("uncertain prompt");
    await prompt.press("Control+Enter");
    await page.waitForFunction(() => deliveries.some(row => row.body.text === "uncertain prompt"), null, {timeout: 200});
    assert.equal(await prompt.inputValue(), "");
    await page.evaluate(() => promptReplies.get("uncertain prompt").resolve(new Response(JSON.stringify({delivery: "unconfirmed"}))));
    await page.waitForFunction(() => AT.sessions.notice.textContent.includes("Delivery uncertain"));
    assert.equal(await prompt.inputValue(), "");
    await page.evaluate(() => promptReplies.set("refused prompt", Promise.withResolvers()));
    await prompt.fill("refused prompt");
    await prompt.press("Control+Enter");
    await page.evaluate(() => promptReplies.get("refused prompt").resolve(new Response(JSON.stringify({detail: "refused"}), {status: 409})));
    await page.waitForFunction(() => app.$("history-prompt").value === "refused prompt");
    await page.evaluate(() => {
      AT.select("failure");
      delays.set("alpha:failure:post", Promise.withResolvers());
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "failure");
    await prompt.fill("retry this");
    await prompt.press("Control+Enter");
    await page.evaluate(() => delays.get("alpha:failure:post").reject(new Error("fixture failure")));
    await page.getByRole("button", {name: "Retry", exact: true}).waitFor();
    assert.equal(await prompt.inputValue(), "retry this");
    assert.equal(await page.locator("#history-thinking-banner").isVisible(), false);
    await page.screenshot({path: `${screenshots}/composer-failed-retry.png`});
    await page.evaluate(() => delays.delete("alpha:failure:post"));
    const previous = await page.evaluate(() => requests.filter(row => row.options?.body.action === "play").length);
    await page.getByRole("button", {name: "Retry", exact: true}).click();
    await page.waitForFunction(count => requests.filter(row => row.options?.body.action === "play").length === count + 1, previous);
    await page.waitForFunction(() => AT.sessions.sid !== null && !AT.sessions.transition);
    await page.evaluate(() => {
      const dormant = bound("sleep-model", "sleep-model-id", "dormant");
      responses.set("alpha:sleep-model", dormant);
      AT.select("sleep-model");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "sleep-model");
    await page.evaluate(() => {
      app.sessionModelById.set("sleep-model-id", "model high");
      app.renderHistoryModel(app.session("sleep-model-id"));
    });
    assert.equal(await page.locator("#history-model").evaluate(node => node.classList.contains("selectable")), false);

    // One-step create (Q1): the form's controls are the footer's, and the new request starts with the typed description.
    await page.evaluate(() => {
      taskItems.set("alpha:one-step", {title: "One step", summary: "Typed description"});
      AT.select("one-step");
    });
    await page.waitForFunction(() => AT.sessions.snapshot?.id === "one-step");
    const oneStep = await page.evaluate(async () => {
      const host = document.createElement("div");
      document.body.append(host);
      const picker = AT.sessions.launchControls(host);
      const labels = [...host.querySelectorAll("select")].map(select => select.getAttribute("aria-label"));
      const choice = picker.choice();
      host.remove();
      const before = requests.length;
      const started = await AT.sessions.startCreated("one-step", choice, "Typed description");
      return {labels, choice, started, play: requests.slice(before).find(row => row.options?.body.action === "play")?.options.body};
    });
    assert.deepEqual(oneStep.labels, ["Provider", "Model", "Reasoning effort", "Permission"]);
    assert.equal(oneStep.started, true);
    assert.equal(oneStep.play.first_message, "Typed description");
    assert.deepEqual([oneStep.play.model, oneStep.play.effort, oneStep.play.permission],
      [oneStep.choice.model, oneStep.choice.effort, oneStep.choice.permission]);
    assert.deepEqual(failures, []);
    console.log("Desktop composer fixture passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
