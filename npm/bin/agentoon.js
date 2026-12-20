#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");
const { resolve } = require("node:path");
const { version } = require("../package.json");

const child = spawn("uv", [
  "tool", "run", "--no-config", "--python", ">=3.11", "--from", `agentoon==${version}`,
  "agentoon", ...process.argv.slice(2),
], {
  stdio: "inherit",
  env: { ...process.env, AGENTOON_INSTALL_METHOD: "npm", AGENTOON_NPM_BIN: resolve(process.argv[1]) },
});
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => child.kill(signal));
}
child.once("error", error => {
  console.error(error.code === "ENOENT"
    ? "Agentoon needs uv on PATH. Install it from https://docs.astral.sh/uv/getting-started/installation/"
    : error.message);
  process.exitCode = 1;
});
child.once("exit", (code, signal) => {
  if (signal) {
    process.removeAllListeners(signal);
    process.kill(process.pid, signal);
  } else {
    process.exitCode = code;
  }
});
