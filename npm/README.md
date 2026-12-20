# Agentoon

Use Codex and Claude Code from a local desktop with project requests, domain knowledge and scheduled memory consolidation.

This launcher requires Node.js 18 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/) on macOS or Linux. It runs the matching Agentoon Python release through uv. Install `dtach` for terminal sessions and sign in to your provider CLI.

```sh
npm install -g agentoon
cd /path/to/project
agentoon init
agentoon service install
```

Open [the desktop](http://127.0.0.1:8550). Skip `init` in an existing Agentoon project. Service installation starts the desktop at login and schedules the Dreamer for this project. Changed notes can trigger billed model calls. Use `agentoon service install --no-dreamer` to leave scheduled dreaming off.

See [installation and updates](https://github.com/danialfarid/agentoon/blob/main/docs/installation.md).
