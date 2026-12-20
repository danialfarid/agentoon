# Install and run Agentoon

Get [Agentoon on PyPI](https://pypi.org/project/agentoon/) or download a [GitHub release](https://github.com/danialfarid/agentoon/releases).

## Requirements

| Component | Requirement |
|---|---|
| OS | macOS or Linux (systemd for the login service on Linux) |
| Python | 3.11 or newer |
| Desktop | `dtach`, a login shell, `lsof` and `ps` |
| File search | Ripgrep (`rg`), recommended |
| Model access | An installed and authenticated Codex CLI, Claude Code CLI, or both |
| uv installation | [uv](https://docs.astral.sh/uv/getting-started/installation/) |
| npm installation | Node.js 18+ and uv |

Agentoon includes the terminal and file browser runtime in its Python package. A separate TermDeck installation is unnecessary for the Agentoon desktop.

For the source and Python package installation paths, install the external programs for your platform if they are missing.

```sh
brew install dtach ripgrep                   # macOS
sudo apt install dtach ripgrep lsof procps   # Debian or Ubuntu
```

Use your distribution's package manager on other Linux systems.

Install and authenticate the provider CLI you plan to use before starting a request. If you already use npm, you can install the providers with these commands.

```sh
npm install -g @openai/codex
npm install -g @anthropic-ai/claude-code
```

Follow the sign-in flow for the provider CLI. You can install only the provider you use. Agentoon can create requests and preview their context without either provider.

## Install from source

With uv installed, open the source checkout or clone it.

```sh
git clone https://github.com/danialfarid/agentoon.git
cd agentoon
uv tool install --editable .
agentoon --version
agentoon --help
```

This makes the `agentoon` command available via uv's isolated tool environment. An editable install uses the checkout's code. Keep the checkout in place, and restart the desktop after updating Python code. Use `uv tool update-shell` if uv's tools directory is missing from your PATH, then open a new shell.

## Package installation

Choose a single installation method to keep the `agentoon` command and updates in the same environment.

### PyPI with uv (macOS and Linux)

```sh
uv tool install agentoon
```

The Python distribution and CLI are both named `agentoon`. uv uses an isolated tool environment. To upgrade a published install, use `uv tool upgrade agentoon`.

### npm (macOS and Linux)

```sh
npm install -g https://github.com/danialfarid/agentoon/releases/download/v0.1.0/agentoon-0.1.0.tgz
```

The npm package requires Node.js 18 or later and uv. Its `agentoon` command invokes the matching Agentoon Python package version in a uv environment. Install and authenticate the provider CLIs and ensure the external desktop dependencies are available. To upgrade the GitHub launcher, install the tarball from the new release. The npm registry listing is pending.

### Homebrew (Apple Silicon, macOS 15 or newer)

On Intel Macs, use uv. [Homebrew has stopped building new Intel macOS bottles](https://docs.brew.sh/Support-Tiers), so dependencies may otherwise build from source.

```sh
brew install danialfarid/tap/agentoon
```

To update a Homebrew install, use `brew update` followed by `brew upgrade danialfarid/tap/agentoon`.

For the published installation methods, check the installed CLI with `agentoon --version` and `agentoon --help`.

## Initialize a project

Change directory into the project you want to use and initialize it.

```sh
cd /path/to/project
agentoon init
```

Initialization creates `.oo/settings.toml`, root knowledge and memory files, and a coding standards file if one is missing. New projects include `[dream]` in their settings. Initialize each project you want to open with Agentoon.

You can register additional domains with `agentoon package FOLDER`. The folder must already exist. Registering a domain creates its own knowledge and memory files, so guidance for that folder can follow future conversations.

## Run the desktop in the foreground

```sh
agentoon desktop
```

Open the printed project URL in your browser. By default the desktop listens on `http://127.0.0.1:8550`. It uses the initialized project's resolved path. To use a different port or launch a particular project from another directory, supply both options.

```sh
agentoon desktop --root /path/to/project --port 8551
```

Press Ctrl-C in the launching terminal to stop the server. Native shutdown detaches running terminals so their processes can survive a server restart. The desktop listens on loopback and uses `~/.agentoon-desktop` for its local state. One desktop can own this state at a time, including when multiple projects are registered.

Use `agentoon desktop --with-dreamer` to run scheduled dreams while the desktop is open. Plain `agentoon desktop` runs with the Dreamer off by default. Alternatively, run `agentoon watch` from the initialized project in a separate terminal to check the schedule every minute.

## Configure the Dreamer

The Dreamer consolidates recent notes into long-term domain knowledge. Edit the existing settings in `.oo/settings.toml`; do this before starting scheduled model work.

```toml
[digestion]
idle_hours = 4
max_hours = 24
daily_at = "03:00"
model = "codex:gpt-6-luna"
effort = "medium"

[dream]
model = "codex:gpt-6.3-astra"
effort = "high"
```

These are the source defaults. Select a provider model and reasoning effort you can access, using `provider:ID` model names and the provider's named efforts. Ensure they appear in the existing `[models]` and `[efforts]` sections. If you use Claude Code exclusively, change both Codex defaults to appropriate Claude models and efforts. An older project can add a `[dream]` section to its existing project configuration.

The `[digestion]` section controls the schedule and separate size-triggered memory compaction. The Dreamer uses the `[dream]` model for its project-wide passes. With these defaults, a changed project is eligible after four hours of inactivity, at 03:00 local time, or after 24 hours of pending changes.

Preview before enabling automatic runs.

```sh
agentoon dream --preview
```

This prints local input sizes, pending groups and the proposed batch as JSON, without changes or provider calls. An idle preview on a new project is expected. The Dreamer runs one bounded batch with `agentoon dream`, or a batch only when due with `agentoon dream --due`.

Agentoon requests, delegated work, dreams and memory compaction use the configured provider accounts and can consume model usage allowances or incur model charges. Large Dreamer inputs and higher reasoning efforts can be expensive. Use `max_input_chars` under `[dream]` to set its input character budget. Consult your provider's available models and pricing before scheduling automated work.

## Run at login

Agentoon's desktop can run as a per-user login service on macOS or Linux with systemd. From the initialized project you want to use as its starting project, run the following.

```sh
agentoon service install
```

This installs and starts one desktop for your user and starts it again at login. By default, it also runs the Dreamer for the chosen start project when `[dream]` is configured. Open the local desktop at `http://127.0.0.1:8550`.

You can configure the port and turn off scheduled dreams at install time.

```sh
agentoon service install --port 8551
agentoon service install --no-dreamer
```

Choose the desired options together in a single install command. The service and foreground desktop share the per-user desktop state. Stop the foreground desktop before installing or starting the service.

Manage the installed service with these commands.

```sh
agentoon service status
agentoon service stop
agentoon service start
agentoon service restart
agentoon service uninstall
```

Restart after a manual upgrade or changing the Dreamer configuration. To change the starting project, port or Dreamer option, run `agentoon service install` again with the desired settings. Status reports whether the desktop is running and where to find its logs. Uninstall removes the login service. Use the foreground desktop when you want to run it manually.

## Updates

While open, the desktop checks GitHub releases hourly. You can also check from Settings. For supported uv, Homebrew and npm installs, review the displayed command and confirm to install. A successful update restarts the managed desktop service, including its scheduled Dreamer. Relaunch a foreground desktop yourself. Source and editable installs require a manual update.

## Migrate an existing project

Projects initialized using the earlier `agentoon.toml`, `tasks/` or `.oo-requests/` layout remain readable. For idle legacy projects, the portable storage migration moves project configuration and request metadata to `.oo/`.

1. Make a project backup and close the desktop and any agents or watchers writing project files.
2. From the legacy project's root, run `agentoon migrate-storage`.
3. Inspect the resulting project files and retained originals in `.agentoon/migration-*/original/`. Review request IDs, parent relationships and the migration diff before committing.
4. Open the project again in the desktop.

The migration refuses request directories with unrelated entries at their top level and retains the original files. Preserve the backup until you have verified the result. Keep private runtime files and backups out of source control.

## Troubleshooting and local data

- If a CLI command is missing, check your PATH and installation method. `agentoon --help` lists supported CLI commands.
- If the desktop cannot launch due to missing programs, install the required native dependencies above. If the port is occupied, choose an unused port.
- If the desktop reports another Agentoon desktop is using its state, stop that desktop first. Different ports still share the same per-user state.
- If a model is missing from a chooser or a Dreamer run fails to select its model, check the provider CLI, account, project model configuration and allowed efforts.
- If dream preview reports blocked or deferred inputs, inspect the domain groups and character counts before running a pass.

The project carries portable settings, knowledge, request briefs, conversation records and recorded usage in `.oo/`. Agentoon's desktop-local state is in `~/.agentoon-desktop`, separate from standalone TermDeck's `~/.termdeck`. Project files and local histories can contain sensitive information. Preserve them where needed and review before sharing. Provider credentials and original transcripts belong to their respective provider CLIs.

See the [README](../README.md) for the domain and request workflow, memory configuration, model routing and CLI previews.
