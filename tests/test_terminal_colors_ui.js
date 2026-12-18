"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const {chromium} = require("playwright");

const staticRoot = resolve(__dirname, "../termdeck/static");
const appSource = readFileSync(resolve(staticRoot, "app.js"), "utf8");
const themeSource = appSource.slice(appSource.indexOf("const makeTerminalTheme ="), appSource.indexOf("const THEME_BY_ID ="));

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport: {width: 900, height: 500}});
    await page.setContent('<!doctype html><html><body><div id="terminal"></div></body></html>');
    await page.addStyleTag({path: resolve(staticRoot, "vendor/xterm.css")});
    await page.addScriptTag({path: resolve(staticRoot, "vendor/xterm.js")});
    await page.addScriptTag({content: themeSource + "\nwindow.fixtureTheme = THEME_DEFINITIONS.find(theme => theme.id === 'dark').terminal;"});
    await page.evaluate(async () => {
      const terminal = new Terminal({fontSize: 14, fontFamily: '"SF Mono", Menlo, monospace', letterSpacing: -0.2,
        theme: fixtureTheme, scrollOnUserInput: false, scrollback: 20000, cursorBlink: false,
        macOptionIsMeta: true, allowProposedApi: true});
      terminal.open(document.getElementById("terminal"));
      await new Promise(resolve => terminal.write("\x1b[31mRed\x1b[0m \x1b[38;5;208mOrange\x1b[0m \x1b[38;2;255;0;128mPink\x1b[0m", resolve));
      window.fixtureTerminal = terminal;
    });
    await page.waitForFunction(() => document.querySelectorAll(".xterm-rows span").length >= 3);
    const values = await page.evaluate(() => {
      const line = fixtureTerminal.buffer.active.getLine(0);
      const cells = [0, 4, 11].map(index => {
        const cell = line.getCell(index);
        return [cell.getFgColorMode(), cell.getFgColor(), cell.isFgDefault()];
      });
      const spans = [...document.querySelectorAll(".xterm-rows span")].filter(span => /Red|Orange|Pink/.test(span.textContent));
      return {cells, colors: spans.map(span => getComputedStyle(span).color)};
    });
    assert.equal(values.cells.length, 3);
    assert.ok(values.cells.every(cell => !cell[2]));
    assert.equal(new Set(values.cells.map(cell => cell.slice(0, 2).join(":"))).size, 3);
    assert.equal(new Set(values.colors).size, 3);
    await page.screenshot({path: "/Volumes/T1/data/trash/agentoon-integration2/ui-polishes/terminal-colors-native-fixture.png"});
    console.log("Terminal ANSI, 256-color, and truecolor fixture passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
