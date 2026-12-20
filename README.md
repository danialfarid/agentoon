# Agentoon

Agentoon is a local desktop for working with Codex and Claude Code across a project. Organize your work into requests, give agents ownership of different folders, and keep project knowledge available to future conversations.

- **Requests** keep the conversation, assigned domain, follow-up work and completion status together.
- **Domain experts** coordinate work with other agents, including dedicated readers, coders, DevOps, UX and browser specialists.
- **Project memory** gives agents relevant standing guidance and recent decisions without having to repeat them in every conversation.
- **The Dreamer** consolidates lessons from requests into the appropriate domains, with review questions in the desktop inbox.
- **The desktop** provides native agent terminals, files, conversation history, request trees and token and cost estimates in your browser.

## Install

Agentoon supports macOS and Linux with Python 3.11 or newer. You'll need the Codex or Claude Code CLI and an authenticated provider account to run model requests.

### Published packages

Install [Agentoon from PyPI](https://pypi.org/project/agentoon/) with [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv tool install agentoon
```

Install the desktop dependencies (`dtach`, a login shell, `lsof` and `ps`). Ripgrep is recommended for file search.

On Apple Silicon with macOS 15 or newer, Homebrew installs the desktop dependencies for you. Use uv on Intel Macs.

```sh
brew install danialfarid/tap/agentoon
```

As a Node.js 18+ alternative, install the 0.1.0 launcher from GitHub. It uses `uv` to run the matching PyPI release.

```sh
npm install -g https://github.com/danialfarid/agentoon/releases/download/v0.1.0/agentoon-0.1.0.tgz
```

See the [installation guide](docs/installation.md) for platform requirements, editable source installs, startup at login, upgrades and migration.

## Quick start

From the project you want to work on, run these commands.

```sh
agentoon init
agentoon desktop
```

Open the URL printed by the desktop (by default on `http://127.0.0.1:8550`). The project picker lets you navigate to other registered, initialized projects.

1. Use **+** in the sidebar to create a request. Give it a short title and describe what you want the agent to do.
2. Choose Codex or Claude Code, the model, reasoning effort and permissions. Send the opening message to start a conversation.
3. Watch the agent's work and any requests it delegates. Answer questions as they appear in the inbox.
4. Review the result and choose **Mark done** when you're satisfied.

Press Ctrl-C in the launching terminal to stop the foreground desktop. To run it automatically at login, use `agentoon service install` from an initialized project. The service starts the Dreamer when the project has `[dream]` settings. See [running at login](docs/installation.md#run-at-login).

## Domains and requests

A domain is a folder with its own project knowledge and scope of responsibility. The project root is a domain, and a larger domain can contain smaller domains. Register only the folders where a distinct area of ownership would help.

The following example assumes an existing `miner/sec` directory in your initialized project.

```sh
agentoon package miner
agentoon package miner/sec
agentoon request miner/sec/filing-review "Which amendments are visible at the cutoff?"
agentoon show miner/sec/.oo/requests/filing-review
agentoon requests
```

These commands register domains, create a request, preview its Agentoon instructions locally, and list requests as JSON. Open the desktop to choose a model and run the request. For a project-root request, use a bare name such as `agentoon request project-review "Review the project structure"`.

Each domain covers its folder except its registered subdomains. Agents receive relevant knowledge from the domain and its ancestors. Keep guidance at the narrowest domain where it applies, and put project-wide conventions at the root. A `Description:` line in a domain's knowledge file helps agents discover its responsibilities.

### Agent collaboration

An expert can assign independent work to domain experts and specialists. New work creates a linked request visible in the request tree. Related questions can reuse an existing conversation. Final results and clarifications go back to the requesting conversation automatically.

| Role | Responsibility |
|---|---|
| Expert | Owns the design and coordinates work in its domain |
| Reader | Investigates local code, data and evidence using scoped read-only tools |
| Coder | Implements changes and verifies them within its domain |
| DevOps | Handles systems, storage, databases and guarded jobs |
| UX | Advises on user flows, layout and accessibility |
| Browser | Researches online and checks live interfaces |

A user-facing expert can delegate anywhere in the project. Delegated experts can assign new work in their own branch and ask an open expert elsewhere in the same request tree for related information. Readers and coders work locally. Every role can consult UX and Browser.

### Working in the desktop

- Choose **Read only**, **Workspace edits** or **Full access (YOLO)** for a request. Review the permission in the composer before sending. Child requests inherit the applicable permissions, and readers have scoped source tools.
- Expand a request with its chevron to view child requests. **Mark done** closes work after review. Use **Show task scheduling** to reveal estimates, dates and time spent.
- Use **Restart with settings** to resume with changed settings, **Fork session** to continue from a copy of the conversation, or **Start fresh** to begin a new conversation with scoped memory. Earlier conversations remain in history.
- Open **Conversation** beside History to browse user messages, assistant replies, questions, answers and exchanges between requests.
- Use **Stop all** to stop the selected terminal and its linked descendants. Requests and their transcripts remain available.
- Use **Settings → Project prompts** for project-specific instruction overrides and **Settings → Font sizes** for appearance.

## Project memory

New projects created by `agentoon init` use the portable `.oo/` layout. The project layout after creating the example request looks like this.

```text
coding-standards.md
.oo/
  settings.toml
  knowledge.md
  memory.md
  requests/
    filing-review/
      request.md
      knowledge.md
      memory.md
      requests.jsonl
      conversation.jsonl
      usage.json          # when usage is recorded
miner/
  .oo/
    knowledge.md
    memory.md
  sec/
    .oo/
      knowledge.md
      memory.md
```

`knowledge.md` contains durable decisions, rules and lessons for a scope. `memory.md` contains recent notes and unresolved items. The request's own memory preserves decisions and context for continuations. Child requests share their top-level request's `requests.jsonl`, with individual notes, responses and parent IDs.

The ID `miner/sec/.oo/requests/filing-review` identifies the owning domain and request. Its portable brief lives in the project root's `.oo/requests/filing-review/request.md`.

Project knowledge, settings and request records can travel with the checkout. Review the files before sharing or committing them, especially conversation logs, notes and request contents, which can include private project data. The desktop also stores local terminal settings, registry, backups, file history and session bindings in `~/.agentoon-desktop`. Provider transcripts and credentials stay with the provider CLIs.

### The Dreamer

The Dreamer periodically reviews changed project knowledge and notes, including open requests. It distills established lessons into the domains where they apply, condenses continuation notes, and can produce linked evidence files under the relevant domain's `refs/` directory. Unresolved decisions and structural suggestions appear in the desktop inbox. Questions for an expert wait for the matching expert.

New projects include these defaults in `.oo/settings.toml`.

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

Adjust the existing sections to select models and efforts available with your provider account. The model IDs must be listed under the corresponding `[models]` provider, and the efforts under `[efforts]`. The Dreamer uses the `[dream]` model for consolidation. Size-triggered memory compaction uses the `[digestion]` model.

```sh
agentoon dream --preview    # inspect the next batch locally
agentoon dream              # consolidate one bounded batch now
agentoon dream --due        # consolidate if the schedule is due
agentoon watch              # check the schedule every minute in the foreground
```

The preview shows the selected model, proposed domain groups, note and character counts, the next batch, deferred work and oversized inputs. It uses no model and makes no writes. Add `--skip-legacy-tasks` to exclude legacy `tasks/` notes.

The scheduler checks for note inactivity, a daily trigger or the maximum age of pending changes (whichever comes first). Omit `idle_hours` or `daily_at` to disable that trigger. Deferred work and answered clarifications can be eligible on the next check. When no work is pending, the scheduler skips the model. Restart the watcher after editing settings.

**Model costs.** Agentoon uses your authenticated provider's models. Agent conversations, delegation, Dreamer passes and automatic memory compaction can consume your plan's usage limits or incur API charges. A Dreamer pass can be substantial, so preview it and choose an appropriate model and effort before enabling scheduled runs. Review the [installation guide](docs/installation.md#configure-the-dreamer) for setup.

The Dreamer groups related requests and domains before applying its input budget. It keeps unrelated groups separate, starts with the oldest pending notes and splits oversized groups into smaller branches or complete requests. Items that cannot fit stay pending and raise an inbox alert. The default character budget is 450,000 for Codex Astra, 750,000 for Claude Fable and 160,000 for other models. Set `max_input_chars` under `[dream]` to override it. Character counts approximate input size. Actual tokens, provider instructions, tool schemas and generated output can vary.

After a completed pass, Agentoon checks the input snapshot for changes before applying staged edits. Files are individually replaced. A crash can leave a partially published batch. Review the changes in the desktop file history or Git.

Older projects without a `[dream]` section retain per-scope digestion through `agentoon digest` and `agentoon watch`. Add a Dreamer configuration to use project-wide consolidation. `agentoon digest FOLDER` still performs the legacy single-scope digestion.

### Automatic memory compaction

Agentoon also checks for oversized short-term notes when agents record them and when the desktop scans a project. Configure the thresholds in the existing `[memory]` section in `.oo/settings.toml`.

```toml
[memory]
compact_after_chars = 20000
growth_chars = 10000
frequent_hours = 24
maximum_chars = 80000

[memory.scopes]
"miner/sec" = 30000
```

Compaction condenses recent notes without changing durable knowledge. Frequent compactions can raise a scope's threshold up to the configured maximum. Set growth to zero for fixed thresholds. `agentoon memory-stats` prints sizes, thresholds and history as JSON. Check `.agentoon/digests/<scope>/compaction.log` for failures.

Portable memory keeps the effective contents in the project files and child request records. Legacy memory logs may use a hidden `.memory-log` directory for summary generations. Keep that directory with its original raw log when working with legacy data.

## Token usage and cost estimates

Hover over a request or open its Info view to see recorded usage. The bottom-bar token and cache meter shows provider-reported tokens grouped by model and role, with an option to include descendants. **Prompt content** shows the byte sizes of instructions, memory, messages and tools passing through the desktop relay.

Agentoon estimates USD costs using standard API rates, including cache reads and applicable input-size pricing. Subscription allowances, service tier adjustments and other charges can differ from these estimates. If pricing or usage is incomplete, the estimate may be unavailable.

The desktop refreshes model availability and standard pricing periodically. Actual model availability depends on your installed CLI and account. See the provider price lists for [OpenAI](https://developers.openai.com/api/docs/pricing) and [Anthropic](https://platform.claude.com/docs/en/about-claude/pricing).

## Reference

### Agentoon MCP tools

The desktop supplies tools appropriate to each role. Codex receives callable names, descriptions and argument types in its instructions. Claude loads the Agentoon MCP server's schemas. Domain paths are project-relative.

| Tool | Use |
|---|---|
| `request(message, domain?, role?, difficulty?, model?, effort?, separate_from?, title?)` | Assign independent work. Omit the domain for local work or a project-wide consultation. |
| `ask(to, questions, options?)` | Ask the user, requester or an eligible request by its `r…` ID. A single question can include options. |
| `final_answer(text)` | Deliver the result to the requester or user. |
| `answer_question(question_id, text)` | Answer a pending `q…` clarification. |
| `cancel_question(id)` | Withdraw a pending question. |
| `remember(text)` | Record concise takeaways, one per line. |
| `list_domains(path?, depth?, search?)` | Discover domains and their descriptions. |
| `list_requests(id?, depth?, search?, domain?)` | Browse open descendants, or find experts within the request tree using a domain. |
| `discover_symbols(symbols, include?, offset?)` | Locate Python definitions, calls and imports across domains. |
| `answer_dream(id, text)` / `read_reference(domain, name)` | Resolve a knowledge clarification or read its linked evidence. |

For example, an expert can use `request(domain="miner/sec", title="Review filings", message="Explain amendment eligibility")`. Agentoon uses an existing expert when appropriate and returns its ID. Use `ask` to continue related work or `separate_from` to explicitly request unrelated work. Multiple independent requests can run in parallel.

Keep destination conversations running for delivery. A reply to a request leaves it available for user review. An answer to a clarification leaves the request's final result and completion status unchanged.

Source readers can use `find_code`, `read_code` and `read_excerpt` for scoped file searches, Python symbols and excerpts. Coders and DevOps can discover reusable checks in the relevant `_scripts/` folder using `list_scripts` and run supported scripts using `run_script`. See [role and tool definitions](agentoon/prompts/README.md).

### Model routing and configuration

Select the initial model and reasoning effort in the desktop. Delegated work uses the current eligible model catalog, folder restrictions and role defaults. When the supported families are available, Codex defaults to Sol Medium for routine experts, Astra High for hard expert work and Terra High for specialists. Claude prefers Opus for routine experts, Fable for hard expert work and Sonnet for specialists. Providers, families and efforts depend on availability and configuration.

A project's `[models]` and `[efforts]` settings describe the fallback catalog and allowed names for configured background jobs. To restrict a domain, edit the existing project settings or register a folder with repeated `--agent provider:ID` flags.

```toml
[domains."miner/sec"]
agents = ["codex:gpt-6.2-sol", "codex:gpt-6.1-terra"]
```

Use available models for your own project. You can set `exclude_dirs` at the top level to exclude folder names from discovery and scheduled digestion.

For additional source checkouts, configure direct sibling folders under the existing `[tools]` section.

```toml
[tools]
sibling_sources = ["planner"]
```

The configured source appears as `@planner` in delegation. Its notes remain in the coordinating project. Source access follows the worker's role and permissions.

### Preview and customize instructions

Open **Settings → Project prompts** to customize the project-specific instructions. Read [the prompt directory](agentoon/prompts/README.md) for composition and provider-specific details.

```sh
agentoon show miner/sec/.oo/requests/filing-review
```

The ordinary `show` command previews Agentoon's prompt without starting a model. For debugging the legacy direct runner, `agentoon show NAME --verbose` launches the selected CLI and captures its first API request locally before inference. `--original` captures the native prompt before Agentoon additions. This can start configured tools and create local indexes. A managed desktop session or resumed conversation can have different context.

```sh
agentoon prompts check        # compare local provider instructions with accepted snapshots
agentoon prompts check codex  # check one provider
```

After reviewing changes, `agentoon prompts check codex --accept` updates the local baseline. Keep prompt snapshots and verbose traces private. Traces can contain messages, code, tool arguments and results.

Codex's shared-cache routing derives a key from project, model, role, owning scope and shared guidance paths, while individual conversations and turn state remain independent. To disable it, set `codex_shared_cache = false` in the existing `[prompt]` section.

### Legacy CLI and migration

Existing `agentoon.toml`, `tasks/` and `.oo-requests/` projects remain readable. The earlier batch runner and board expose compatibility commands including `task`, `run`, `resume`, `follow-up`, `delegate`, `finish`, `archive` and `board`. Use `agentoon --help` or `agentoon COMMAND --help` for their arguments. The legacy board listens on port 8540 and uses a separate TermDeck instance for terminals.

For portable storage, see [migrating an existing project](docs/installation.md#migrate-an-existing-project). It uses `agentoon migrate-storage` to retain originals and verify request IDs and relationships. Agentoon leaves changes in the working directory for your review.

The Ops CLI also remains available for managed jobs and capacity checks. `agentoon ops --task NAME` serves Ops over MCP stdio, and adding an operation accepts a JSON object on stdin. Writable Ops can execute commands as the current user. See the [Ops instructions](agentoon/prompts/operations.md) for supported operations, reservations, budgets and host configuration.

## TermDeck

Agentoon includes its own terminal and files runtime. [TermDeck](https://github.com/danialfarid/termdeck) is a separate product with its own installation, server, settings and data. Agentoon uses `~/.agentoon-desktop` and a loopback-only desktop on port 8550 by default.

See [desktop updates](docs/installation.md#updates) and the [release checklist](docs/releasing.md).

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for bundled components and attribution.
