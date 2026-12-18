# Agentoon

Agentoon organizes Codex and Claude Code conversations as requests. Every request belongs to a domain. The project root is a domain, so a project-wide change and a question about a single package use the same workflow.

## Quick start

Use Python 3.11 or newer on macOS or Linux. Install this checkout with `uv tool install --editable .` and authenticate the provider CLIs you plan to use. In a target project with an existing `miner/sec` directory, try the following.

```sh
agentoon init
agentoon package miner
agentoon package miner/sec
agentoon request miner/sec/filing-review "Which amendments are visible at the cutoff?"
agentoon show miner/sec/.oo/requests/filing-review
agentoon requests
agentoon desktop
```

Use a bare name such as `filing-review` to create a root request. Creation and preview run locally. Choose a model and start the conversation in the desktop. Existing `tasks/` and `.oo-requests/` folders remain readable in place.

## Desktop

On macOS or Linux, install the Agentoon wheel in its own environment, separate from any standalone
TermDeck installation. The wheel includes the TermDeck runtime, native Files and browser assets.
Install the native TermDeck prerequisites (`dtach`, a login shell, `lsof` and `ps`). Ripgrep enables file
search; install and authenticate Codex or Claude Code separately before starting an agent.

```sh
cd /path/to/project
agentoon init                  # only if the project does not already have agentoon.toml
agentoon desktop               # http://127.0.0.1:8550
# alternatively:
agentoon desktop --root /path/to/project --port 8551
```

Open the printed `/p/<slug>` URL yourself. The desktop registers the exact resolved project directory
without initializing it, and `/` opens that project. Use the native project picker to navigate to
other registered projects. One desktop process owns `~/.agentoon-desktop` at a time, even across
different ports. Its registry, settings, backups, replay and dtach sockets are separate from standalone
TermDeck. Provider transcripts still belong to their original provider CLI.

The desktop listens on loopback only. It does not enable LAN access, remote relay, native updates
or service restart. Opening the desktop checks for oversized memory. Only scopes needing compaction invoke a background model. Task actions launch managed sessions;
ordinary terminal, import and fork controls are disabled. Stop the foreground server with Ctrl-C.
Native shutdown detaches running sessions; it does not automatically kill them.

### Project layout

The project root and each domain store notes and requests in a hidden `.oo/` directory. Each request has its own notes alongside its description.

```text
miner/sec/
  .oo/
    knowledge.md
    memory.md
    requests/
      filing-review/
        request.yaml
        knowledge.md
        memory.md
```

Agentoon creates the requests directory on first use. Keep `agentoon.toml` at the project or domain root. For older projects, move the domain’s existing `memory.md` and `knowledge.md` into its `.oo/` directory together while the domain is idle. Agentoon can still read old locations and rejects conflicting copies. Leave existing request paths in place to preserve their session bindings.

### Working in the desktop

Create a request under the project or a domain. Select it to view its conversation. Choose the model and effort before starting. **Terminal → Restart** retains the provider conversation. **Renew session** replaces it and keeps the request identity. Direct follow-ups use the current conversation.

A request lives under its domain in `.oo/requests/<name>/`. The folder holds `request.yaml`, assignment text, settings and notes. A child records its parent in `.requester`, so the sidebar can show a request in `miner/sec` beneath the project request that started it. Domain conversations inherit domain and parent request notes. Sibling notes stay separate. The latest completed response is saved in `response.md`.

### Agentoon MCP

| Tool | Use |
|---|---|
| `request(to, requirements)` | Address a domain path, `/` for the project, `.` for the current domain, or a local specialist named `reader`, `coder` or `ops`. Model and effort are optional. |
| `respond(text, to?)` | Deliver a result, or answer a clarification by supplying its `q…` ID. |
| `cancel_request(id)` | Withdraw a pending clarification or a numbered user question. |
| `remember(text)` | Record short takeaways for future work. |
| `list_domains(path, depth, search)` | Discover domain paths and short descriptions. Filters are optional. |
| `list_requests(id, depth, search)` | Browse the current request and its descendants. Filters are optional. |

A new work request returns an `r…` ID. Use that ID as the destination only for a direct continuation. Different work gets a fresh request. Replies arrive in the requester's active conversation automatically. Keep the destination conversation running for delivery.

Specialists can send clarifications to `requester` or `user`, cancel them and respond. Only domains can start work requests, browse directories and record notes. Readers discover their scoped search and excerpt tools through MCP. Tool arguments are structured and results are plain text.

### Questions

Use `request(to="requester", requirements="…")` to clarify the assignment. A top-level request routes that question to the user. User questions can include suggested options and accept free text. Independent work may continue. Numbered user questions remain bound to the original asking terminal.

### Conversation

Select a request and click **Conversation** (the speech bubbles beside History in the bottom bar). The timeline shows your messages, assistant replies, questions, options, answers and direct exchanges with other requests. It opens at the latest message and refreshes while visible. Scroll up to read earlier messages without losing your place. Click again or press Escape to return to the terminal.

The view reads verified Codex and Claude transcripts across session renewals. Agentoon keeps its own question and request exchanges in the desktop data directory under `agentoon-conversations/`. These local files may contain private project material. The view leaves out tool output and internal reasoning. Missing provider history and older questions without a recorded prompt cannot be recovered. The conversation stays out of memory digestion and is never automatically injected into a new session.

### Desktop storage

The project settings control manages `.agentoon/settings.json` and the append-only `.agentoon/status.md`. You can switch to a dedicated directory under `~/.agentoon/projects` or choose a custom directory. Switching uses the selected location's files and leaves the previous files in place. Export and import apply to preferences. Tickets and memory stay in their owning folders. The local terminal registry and coordinator identities remain private to this desktop.

## Legacy board and standalone CLI

The standalone board and batch runner retain the earlier task, planning and completion interfaces for compatibility. The desktop uses the request workflow above.

### Two-column task board

Agentoon bundles the Planner board source and assets; no sibling Planner checkout or extra is needed for the Markdown task board. The standalone Planner checkout, service and database remain independent. The optional `legacy-planner` extra supplies dependencies for the bundled legacy server and storage modules; the Agentoon board does not run those flows.

Run `agentoon board` from a configured repository and open [the local board](http://127.0.0.1:8540). Use `--port` for the board and `--termdeck-port` for a separate TermDeck instance. The legacy board targets a separately running TermDeck. Install standalone TermDeck in a separate environment if you use that workflow. The board listens on loopback.

- The searchable project and domain pickers list valid Agentoon projects and scopes. Click a breadcrumb label to navigate, or double-click it or use its chevron to open a picker. Each tab's project selection is validated on every data request; switching projects does not move tasks. The unqualified startup board remains usable for its own project when TermDeck is offline or the project is unregistered; explicit selections require an available registration. The header **+** can register an existing folder through TermDeck's native picker. It does not initialize the folder; an Agentoon configuration must already exist before the board can switch to it.
- The domain picker and directory breadcrumbs filter the board independently of task ancestry. **All** shows every scope; a domain includes its descendant domains. Tasks assigned across domains remain under their real parent, with a parent link when that parent is outside the view. Task breadcrumbs navigate the actual task tree.
- The header **+** and task add controls open an inline task title: Enter creates it and Escape cancels. Newly created tasks default to priority 3, size M and impact 3 when no estimate is supplied; existing missing values remain unchanged. Use a card's expand and focus buttons for details or a full-screen branch; card text remains selectable. Use task breadcrumbs or browser history to navigate. Peers use two columns, falling to one on narrow screens and nested previews. Use the pencil, inline descriptions and action menu to edit tasks or move an idle plan.
- Priority **P** is separate from **EI**, the impact level divided by size level: XS through XL map to levels 1–5. The visual P/I/E editor saves a size, not numeric work points. Existing numeric estimates remain stored and map to levels at 1, 2, 3 and 5; a size overrides them for display. A parent without an estimate uses a complete leaf-point sum when available, otherwise M. Missing priority or impact displays level 3. EI sorting uses the unrounded ratio descending, then higher impact; weighted progress retains its own calculation.
- The canonical `task.yaml` stores title, status, priority, size, impact, optional `end_date`, and separate Markdown `description` and `requirements`. The size control and calendar save independently; legacy numeric points remain readable. Existing `desc.md` and `task.md` are read without conversion. An edit writes only `task.yaml`; legacy files remain untouched, and `task.md` preserves assignments and replay. Click either part of an open coordinator description to edit inline. Save with Ctrl/⌘+Enter. Agent assignments and completed descriptions are read-only. Progress stays separate.
- Explicitly convert one existing task with `workspace.migrate_task(workspace.task("name"), priority=3)` on a configured `Workspace`. Conversion is idempotent, preserves legacy files and maps numeric points to a size without removing points. Inferred statuses remain `auto`; no bulk migration occurs on read. YAML parsing rejects duplicate keys, aliases, merges and unknown fields. PyYAML rewrites formatting and does not preserve YAML comments on edits, although Markdown field values are retained.
- Two or more finished siblings form a tinted stack: expand it to open individual cards, then use the recollapse control. A single finished card opens directly. The same rule applies to top-level tasks.
- Code, Ops and Reader specialists have role icons; a pulsing dot identifies live work. Cards show available work duration, creation age and recent meaningful updates. The active-children control retains paths to active descendants, and its setting persists per project. In reorder mode, use the grip or its arrow keys to reorder eligible peers. Short role prefixes appear on new worker terminals only.
- The card chat button opens the task chat; drafts survive board refreshes. The header **TermDeck** button opens the full workspace at `/p/{project}?agentoon=1`, transcript first. Its filtered task sidebar contains the opened and selected tasks, active work, saved-history tasks and their ancestors; use its return control to return to the board. Files are rooted at the assigned source or owning domain when available, otherwise the project. TermDeck provides settings and an interactive terminal for a live session. For a closed worker, the saved receipt can provide paged transcript history when the local history is available.
- The Planner API at `/api/items` reads cards and accepts POST with a description and optional name, goal, owner, parent, size, impact, eta_date and status. PATCH accepts an id and changed size, priority_level, impact or eta_date; null clears ETA. Legacy numeric points remain supported by the API. Rename with title or move a plan with status in a separate PATCH. The board stores project-local sort, reorder mode, manual order and active-only parent preferences in `.agentoon/board.json`; guarded PATCH `/board-settings` merges those fields. POST and PATCH require JSON and a matching Origin. Finishing and archiving stay in Agentoon.
- **Start** opens an interactive coordinator in TermDeck. Choose the model and reasoning effort in the launcher. Set size and impact on the board. A coordinator or domain can call `create_subtask(name, description, goal)` to track work without dispatching it.
- **Needs attention** lists structured `ask_user` requests. Select an option or type an answer. Blocking requests end the worker’s current turn. A nonblocking request allows the worker to continue independent work. Only blocking questions release the execution slot. The runner sends the answer to the same session before accepting completion. An interrupted or unconfirmed delivery needs terminal inspection before retrying. The board is for trusted local users.
- **Memory** shows sizes, effective thresholds and the timestamped history of compactions and digestions. The board can browse tasks while TermDeck is offline. Start the service to launch agents.

Run `agentoon prompts` for the editable Markdown directory. See [prompt order and per-role exceptions](agentoon/prompts/README.md).

## Starting a task

Use **+** in the desktop sidebar to create a task. Choose the provider, model and effort. **Play** starts with the task brief. An edited opening goes through unchanged. The coordinator acts on clear requests and groups unresolved decisions in one numbered `ask_user` message. Explicit permission boundaries still apply.

Coordinators start with Codex workspace-write or Claude accept-edits. Agentoon filters delegated workers’ prompts separately. The legacy `agentoon termdeck` command can register a project with a standalone TermDeck server. Use `agentoon desktop` for the task sidebar and inbox.

The coordinator can use `agentoon delegate NAME --list` to inspect the project overview, domain directory, resumable agents and routing instructions, and pipe a JSON children plan to `agentoon delegate NAME` in that terminal. Include `--write` for requested coding work. Submitting a plan dispatches it immediately. The coordinator runs the plan and opens native Codex or Claude terminals in its TermDeck project and worktree, titled by scope and purpose, for example `miner/sec/filings · Verify acceptance times`. The full task path remains the stable ID in context, the map and task records. Workers do not run nested Agentoon commands. Pass both `--write` and `--permission full-access` for approved unrestricted coding; neither flag elevates a delegated domain or task worker. The coordinator receives the answers in its original conversation. Use the child and follow-up formats below. The standalone `agentoon run` workflow still starts batch work immediately.

## Provider instructions

Open **Agentoon settings → Prompts** to edit provider, permission and role instructions for the selected project. See the [prompt directory](agentoon/prompts/README.md) for the exact composition and provider review process. The loopback relay adds role guidance to Codex developer messages or Claude system blocks and keeps scoped evidence at user priority. The visible request contains the actual assignment.

For Codex workers the relay derives a stable upstream `session-id` and `prompt_cache_key` from the project, model, worker role, owning scope and ordered paths of shared guidance and memory. Two domain workers for the same package can share routing across tasks. A subpackage or a code worker has its own key. Ops uses its dedicated scope. Individual task paths, goals, task notes and file contents stay out of the key. Editing a file preserves routing, while adding or removing a shared guidance path changes it. Only matching prompt prefixes are eligible for reuse.

The CLI thread, provider conversation, tools, turn state and message history remain independent. Claude requests retain their original cache settings. Set `codex_shared_cache = false` under `[prompt]` to keep Codex's original identifiers. The optional trace field `cache_scope` identifies the routing group. It does not measure a cache hit or cost savings.

Both CLIs load a short base through their own system instruction file option. The relay adds the provider abridgment, shared rules, selected permission level and role instructions in that order. Launch flags continue to enforce permissions. Full access inherits the project rules without extra permission boilerplate. Restricted Codex sessions keep runtime facts about writable paths, approvals and network restrictions. If the native sandbox cannot be identified or disagrees with the launch mode, its instructions stay visible.

From the project root, run `agentoon prompts check` after upgrading Codex or Claude. It compares the local CLI originals and the current abridgments to the last accepted snapshots. Select one provider with `agentoon prompts check codex` or `agentoon prompts check claude`. The command returns 1 for a changed or missing snapshot. Run `agentoon prompts check codex --accept` after review to update just that local snapshot. On a new project, `agentoon prompts check --accept` records both. The manual check makes no inference requests upstream. Keep these local provider snapshots out of source control.

The relay never reads these snapshots. The worker `[prompt].exclude` list still controls separate metadata such as Git status, the skills list, command history, native delegation and tool-free jobs. Legacy `model_catalog` settings are accepted for compatibility. The Claude replacement already omits the catalog.

## Inspecting API prompts

`agentoon show filings` renders Agentoon's own prompt. `agentoon show filings --verbose` launches the selected direct CLI and its configured tools, captures the first model request on loopback and returns a local error to the CLI before inference. This preview does not run the task or create a task checkpoint. Tool startup can create local indexes. A TermDeck session or resumed conversation can have different context.

```sh
agentoon show filings --original 2>original.jsonl
agentoon show filings --verbose 2>preview.jsonl
jq '{provider,removed,bytes_before,bytes_after,context_bytes,context_sha256}' preview.jsonl
jq -r '.prompt.input[]? | .content[]?.text' preview.jsonl
agentoon run filings --verbose 2>run.jsonl
```

`-v` or `--verbose` also works with resume, follow-up, digest and watch. Actual runs make normal model calls. Outside the TermDeck launcher, each captured request prints a JSON line to stderr with the provider, request number and prompt fields, including available instructions, messages, tools and reasoning settings. Codex can defer tool descriptions until requested. Claude uses `.prompt.system` and `.prompt.messages`. Treat traces as private. They omit HTTP headers but can contain code, user data and tool output. Keep them outside version control. With `agentoon delegate NAME --verbose` or `deck --verbose`, only request sizes and the private temporary trace path print to the terminal; request contents go to that file.

When context is added, `context_bytes` and `context_sha256` describe the UTF-8 text, not the entire provider prefix or a cache hit. Codex targets ChatGPT's Codex endpoint or the local proxy set by `AGENTOON_CODEX_BASE_URL`. Claude targets Anthropic or `ANTHROPIC_BASE_URL`. Runs without automatic context (such as digestion) bypass the relay when verbose logging and exclusions are both off. An already running TermDeck session cannot be retroactively traced or given a new relay.

## Scopes

Set `exclude_dirs` in the root configuration to skip directory names during domain discovery and scheduled digestion. Explicitly addressed scopes remain accessible.

Every domain can have `.oo/knowledge.md` for durable rules and decisions that apply to the folder and its descendants, `.oo/memory.md` for recent notes and agentoon.toml for local overrides. Initialize folders as needed. Each task also retains task.md for the original assignment and replay; the board uses the brief in task.yaml when available. Use `agentoon task filing-review/trace-acceptance "Trace the acceptance check" --description "Trace acceptance checks" --kind domain --package miner/sec --model codex:gpt-6.2-sol --effort medium` to create a nested task manually. Run a manually created child by its full task name. Automatic plans create their own new children.

A coordinator receives project knowledge and the task chain. Repeat `--package` to request a separate domain worker for each folder. The coordinator supplies a focused question to each and receives only its answer. A direct `--kind domain` assignment targets exactly one folder.

For a request in miner/sec, Agentoon loads project, miner and miner/sec knowledge in order, followed by recent notes from those domains. Keep ancestor knowledge limited to rules shared with descendants. Workers also receive the task chain, with knowledge.md followed by memory.md at each level. Only the owning domain can submit package notes, including while delegating an edit. The runner applies their edits before starting child work.

Existing scopes using mem-lt.md and mem-st.md continue to work in place. Rename each file to its new name to switch. If both names exist for the same purpose, Agentoon reports the conflict. Automatic digestion recognizes memory.md alongside knowledge.md or agentoon.toml, so unrelated standalone notes are skipped.

### Sibling checkouts

List individual sibling directory names under `[tools]` in the coordinating project's `agentoon.toml`, for example `sibling_sources = ["planner"]`. Select that source with `"packages":["@planner"]`. The delegate directory lists configured choices. Names resolve to direct, non-symlinked siblings of the project.

The terminal stays in the coordinating project. The selected checkout is supplied as source context. Writable coders receive that directory through `--add-dir`; read-only Claude workers receive it for native reads. Readers resolve excerpts there. The coordinating project keeps its own standards, tasks and sibling notes in local storage. Notes for `@planner` live under `.agentoon/sources/planner/`. This hidden folder is outside automatic digestion.

Child tabs show a short action such as `Fold finished cards`. Session details include the role and source. Put files, symbols, edits and checks in the assignment. The API context supplies the standing rules and selected source root.

### Reader role and progress

Route questions and changes through the domain owner. Only that owner may delegate a reader or coder within its own package. Readers answer in plain language using scoped read-only tools. They cannot delegate or record notes.

Tasks and owners can use `list_domains(path="miner", depth=2, search="filings")` to see registered paths and short descriptions. The default starts at the project root. `list_tasks(task_id="", depth=1)` shows the current task and its immediate children. An optional search filters by path or title. Omitting depth includes all descendants. The task directory stays within the caller's subtree.

`find_code` lists package-relative paths matching a file glob such as `*.py`. Provide a literal `match` to get the first matching line per file. Use `offset` for additional pages. Content search skips binary files and files over 16 MiB. Hidden directories, task directories, dependencies, build output, configured exclusions and symlinks are omitted.

`read_excerpt` scans one UTF-8 file by line or literal match. It returns numbered excerpts up to 500 characters per line and 6,000 characters per call. Hidden paths, symlinks, Agentoon task storage, binary data and lines over 4 MiB are excluded. Use Ops for host access. A reader works on local files.

Agentoon reports queued, working, waiting and review phases automatically. Optional milestones from `update_work(status=…)` appear in `agentoon tasks` separately from memory. Agents have no reporting schedule.

## Legacy task planning

Create a project task with `agentoon task filing-review "Check amendment eligibility"`. For work confined to a domain, use `agentoon task miner/sec/tasks/filing-review "Check amendment eligibility"` after registering that domain. Use the same name in later commands. A domain keeps its tasks and archive under its own directory.

`task.md` retains the original assignment. Supply `--requirements` at creation or edit `task.yaml` to plan the work. A sample card follows.

```yaml
title: Review filing eligibility
status: backlog
priority: 2
size: M
impact: 4
dependencies: [check-source-times]
description: |
  Compare the proposed cutoff with existing filing times.
requirements: |
  Report any changed eligibility with evidence for each change.
```

Statuses are `backlog`, `active`, `blocked`, `done` and `auto` (inferred). Size estimates work; impact ranges from 1 to 5. The provider's reasoning effort is selected separately. Legacy tasks work without `task.yaml`.

Use `agentoon tasks` for JSON records or `agentoon tasks --owner miner/sec` to limit the list to a domain. Use `--owner .` for the project. The map shows active and blocked work and counts backlog items. Done tasks remain available for iteration. The list infers working agents from task locks and checkpoints. A pending TermDeck receipt can supply a session ID for opening a terminal. Check TermDeck for live state.

Each task record includes its `kind`, a project-relative `file` to open and nested `subtasks`. Each top-level record lists the working agents for its whole tree. A follow-up can link to the pending turn’s TermDeck session. Records can carry a size and, for legacy tasks, stored numeric points; neither is guaranteed to be present.

Use `agentoon finish filing-review "Reviewed all cutoffs"` for an interactive task. Completion keeps the task in place. Only after explicit approval for this specific task, run `agentoon archive filing-review --approve`. The review checks for pending work and moves the whole tree into the owner's `tasks/archive/` directory. Scheduled digestion never archives tasks.

## Parent-selected routing

Choose an allowed `provider:ID` for each new child. Agentoon fills omitted effort with medium when supported, otherwise the first eligible effort reported for that model. An explicit supported effort still works. Named follow-ups take only `follow-up` and `goal`.

Use `agentoon delegate NAME --list` to see `available` (each explicit model mapped to its provider's effort names) and any `allowed_models` restrictions by package or `tasks`. An empty restriction list means no matching CLI and model are available. Delegating workers get these choices in the API context, not in the visible assignment. Agentoon validates the entire plan before starting children. A missing executable, unknown model, unsupported effort or folder mismatch stops the plan rather than substituting another route.

```json
{"children":[{"name":"verify-acceptance-times","kind":"domain","packages":["miner/sec/filings"],"goal":"Compare acceptance evidence at the cutoff.","description":"Verify acceptance times","model":"codex:gpt-6.3-astra","effort":"high"}]}
```

`agentoon levels miner/sec` shows allowed agents and source metrics. `agentoon map` refreshes the overview without digestion. Max CC is the highest cyclomatic complexity in the folder's direct files. The task table includes open tasks, with paths relative to tasks/. Agentoon checks locks, saved plans, results and pending follow-ups. An interactive task between delegations may show unknown.

Every **new child** needs both fields, including nested code workers and manually created subtasks:

- `name`: a unique, lowercase action slug like `verify-acceptance-times`. Use hyphen-separated letters and digits with at least two words containing letters. Describe the action and subject; Agentoon checks structure, not a list of verbs.
- `description` (CLI: `--description`): a short action and subject on one line, at least two words and at most 120 characters. Do not repeat the package, paste a prompt or include private details. Agentoon stores this as `title` in `task.yaml`; older tasks can fall back to `Description:` in `knowledge.md`. Top-level task descriptions are optional.

Use a two to four word action such as `Label worker tabs` for the description. Child titles are limited to 28 characters. Older tasks without descriptions use a readable form of their original name. Existing plans, interrupted delegations and named follow-ups keep their original identifiers.

An interactive coordinator can list and delegate without its own route. For standalone runs, supply both choices to `task` or `deck`.

```sh
agentoon task review "Check amendment handling" --model claude:sonnet --effort high
agentoon package miner/sec --agent codex:gpt-6-luna --agent claude:sonnet
```

Task-local `.assignment.json` holds `model` and `effort`, not the task TOML. Before launch Agentoon adds `route` with `provider`, `name` and `effort`. Resumption and named follow-ups keep recorded routes even after catalog changes. An old request without a recorded route needs an explicit pair before it can launch. Project and package defaults and complexity thresholds do not choose routes.

### Choosing agents per folder

Use `package` to initialize a folder. Restrict its domain and code workers with e.g. `agents = ["codex:gpt-6-luna", "claude:sonnet"]` in the folder's agentoon.toml. Subfolders inherit this list until they supply another.

Configure model IDs and effort names by provider in the root agentoon.toml. Only providers on PATH appear in `available`. This checks for the executable, not remote account access.

```toml
[models]
codex = ["gpt-6-luna", "gpt-6.2-sol", "gpt-6.3-astra"]
claude = ["haiku", "sonnet", "opus"]

[efforts]
codex = ["low", "medium", "high", "xhigh"]
claude = ["low", "medium", "high", "xhigh"]
```

Agentoon reads older numbered catalogs in memory without rewriting the project. Migration keeps distinct provider IDs, ignores weights and translates legacy digestion settings using the first configured model in the group and its provider's effort list. When replacing the catalog, also set the explicit [digestion](#digestion) pair. Provider execution failures surface to the caller without automatic fallback.

## Workers

The default kind is task. It coordinates decisions and writes self-contained child goals. A domain sends discovery to a low-cost reader, then decides behavior and specifies edits and checks. It can verify unresolved details directly or inspect source when delegation is unavailable. A code worker implements and verifies the request using coding-standards.md. Inspect files normally with shell and `rg` where available, or Claude native Read, Grep and Glob. Use Reader for targeted evidence. Use `--kind code` for direct coding assignments. Outside the TermDeck launcher, pass `--write` to enable requested source edits. Use `--debug` for explicitly authorized debugging. Set tools.debugger to your debugger's stdio command and arguments. The supplied command uses a local Node installation of mcp-debugger. Debugging runs real code.

The direct backend uses Codex exec and Claude print sessions. Domain workers and single-package coders retain their conversations for same-parent follow-ups. Independent runs can work concurrently in the same project and edit the same source tree. Activity markers report running tasks without reserving files. The runner supplies the scoped prompt and keeps raw tool activity out of the parent's prompt. Provider tools and platform instructions can still add context. Package selection scopes context, not filesystem reads. A writable worker has project-level access.

Set `backend = "termdeck"` with a running local deck to use its MCP server. The executable must support `termdeck mcp`. Agentoon checks `AGENTOON_TERMDECK` first, then `tools.termdeck` in the project root’s `agentoon.toml`, then `termdeck` on PATH. For example:

```toml
[tools]
termdeck = "~/bin/termdeck"
```

Agentoon checkpoints the TermDeck session ID and prompt stamp in `.termdeck.json`. New worker receipts bind a versioned request to one task, turn, reply and validation mode. Workers call `finish_work` or, when eligible, `submit_plan` through Ops or Reader MCP. Rejected arguments can be corrected. No terminal answer is required. The runner validates the durable reply again and records notes and checkpoints. Direct workers still return JSON; coordinator tools do not receive completion access. Before closing the terminal Agentoon saves the answer and a separate `.*.agent.json` receipt for that turn containing the TermDeck `session_id`, provider `agent_session_id`, route and, when captured to a file, trace path. TermDeck hosts interactive provider terminals and may supply additional tools. Set AGENTOON_CODEX_BASE_URL to an existing loopback HTTP proxy if using one.

For an interrupted interactive `delegate`, reissue the identical unfinished named domain request on stdin with the original coordinator name, `--write` and permission settings. Agentoon checks the saved domain session, goal and scope, then reuses the domain plan and child checkpoints. Older requests lack a permission checkpoint; verify the original flags before retrying. Use a named follow-up for a completed domain, not a repeated name.

Only legacy pending receipts without a completion binding use stamped terminal responses. If a stamped wait times out and an idle session has a later final, Agentoon stops without taking that answer or closing the terminal. The coordinator must inspect the reported `.termdeck.json` and session transcript. An intervening message can put the final under another prompt. Only after verifying the exact continuation and its answer in the same session, replace just `since` in the pending receipt with that continuation’s original TermDeck prompt stamp, including the prompt mark. Never substitute a bare timestamp or an unrelated answer. If uncertain, leave the receipt intact and stop. Otherwise reissue the approved request as above.

Use `resume` with the original task name and write/debug flags after interruption. It reuses saved plans and results, and waits on outstanding TermDeck receipts. Inspect any unfinished direct edit before resuming because a killed process can leave partial changes. Malformed responses are saved as hidden .reply files in the task folder for inspection and correction. A completed task returns its stored answer. Use a new task for a different goal.

## Operations

Use Agentoon Ops directly for routine work. A task or domain can instead assign one `kind: "ops"` worker for coordination or diagnosis. Use an action name such as `ops-plan-rebuild`, a description such as `Ops · Plan rebuild capacity`, an explicit model and a self-contained goal without packages. Give it the workload requirements. Its context contains shared project rules, the Ops guide, optional host guidance in `~/.config/agentoon/ops/knowledge.md`, project Ops notes in `.agentoon/ops/` and its own notes. Keep package-specific paths with the owning domain.

Interactive Agentoon sessions expose machine and job tools only to Ops. Read-only Ops can check capacity. The complete Ops server requires both `--write` and `--permission full-access` for delegated work. Standalone CLI operations and noninteractive MCP servers retain their own permissions. A complete server can run arbitrary commands as the current user. Task ownership separates cooperative callers using the same account. A memory cap is sampled, and a command can still write to disk or use the network.

`agentoon ops --task NAME` serves MCP on stdio. Add an operation name to read one JSON object on stdin. For example, from the project root on macOS or Linux run this disposable one-off and use the returned job ID to check it.

```sh
agentoon ops --task example machine_status
printf '%s\n' '{"argv":["/bin/echo","ready"],"cwd":"/","memory_gib":0.25,"timeout_seconds":10}' |
  agentoon ops --task example --write run_guarded
printf '%s\n' '{"job_id":"JOB_ID"}' | agentoon ops --task example --write inspect_job
```

- `machine_status` shows measured availability, existing leases and remaining capacity. `find_machine` checks an ordered list of machines, defaulting to local. The actual reservation checks capacity again under a file lock.
- `reserve_resources`, `renew` and `release_resources` cover local work outside the runner. Leases share a ledger by user and host across projects. Storage is counted per device. Set host limits in `~/.config/agentoon/ops.toml`. Optional keys include `memory_gib`, `storage_gib`, `cpu_cores`, `free_memory_gib`, `free_storage_gib`, `heavy_gib` and `heavy_slots`. The last two define the size threshold and concurrent slot count. Reservations are conservative because live usage can overlap with outstanding leases.
- `run_guarded` takes its own renewable lease. CPU and storage are admission estimates. A detached supervisor samples aggregate process memory every 100 ms using macOS physical footprint or Linux RSS. A breach or timeout stops the process group and tracked children. Short spikes or processes that detach before discovery can escape sampling. `wait_for_resources` retries until admission or cancellation. Priority adjusts the retry interval. Runtime starts after admission. `job_status`, `inspect_job` and `cancel_job` use the same task and machine. Logs retain the last 64 KiB. The state directory is `~/.local/state/agentoon/ops`. Set `AGENTOON_OPS_HOME` only for isolated testing to redirect both configuration and state.
- `create_workspace`, `storage_analysis` and `cleanup` use the host's `scratch` setting, then the project's `tools.ops_scratch`, then local state. Cleanup previews an owned workspace unless explicitly confirmed. Recheck actual free bytes after removal.
- `transfer` copies a single regular file to a new absolute path inside an owned workspace. Resuming verifies the partial file and completion verifies SHA-256. `require_thunderbolt` checks the route and interface. `minimum_mib_s` reports whether the measured rate met the target. Verified data is retained even when throughput is low.

Remote hosts are opt-in. Under `[hosts.NAME]` in the host configuration set `address` for SSH. Pulling a file requires `interface`, absolute `source_roots`, remote Python 3 and a verified SSH host key. Remote jobs and status require `project` pointing to an initialized remote project and optionally `agentoon` pointing to the executable there. Use the same machine when checking a remote job. Resource policy is local to each host.

## Named follow-ups

Reuse a conversation for short continuations of the same investigation. Start a new worker with a self-contained goal for a new assignment or when repeated follow-ups have made the previous session long.

Delegators see their own task tree and resumable children. The domain outline lists registered ancestors and descendants of the assigned scopes, skips test directories and uses the Description line in each domain’s knowledge.md. The prompt caps that outline at 4,000 characters. Use `agentoon delegate NAME --list` for the full scoped outline. Where a folder restricts model selection, the directory includes the allowed model names. Give a new agent a unique `name`. A related question uses `follow-up` alone to address the original agent. Supplying both fields is an error.

```json
{"children":[{"name":"check-amendments","kind":"domain","packages":["miner/sec"],"description":"Check amendment eligibility","goal":"Which amendments qualify?","model":"codex:gpt-6.2-sol","effort":"medium"}]}
```

After the reply, the parent can send another message in the same conversation.

```json
{"children":[{"follow-up":"check-amendments","goal":"What happens at exactly the cutoff?"}]}
```

The CLI accepts the existing task path.

```sh
agentoon task filings "Which amendments qualify?" --description "Check amendment eligibility" --kind domain --package miner/sec --model codex:gpt-6.2-sol --effort medium
agentoon run filings
agentoon follow-up filings "What happens at exactly the cutoff?"
```

The original domain, provider session ID, model and effort travel together. The original domain keeps its binding in `.domain.json` and stores follow-up checkpoints under `.turns/`. Its initial goal and answer stay intact. For a failed CLI follow-up run `agentoon resume filings` with the same flags. TermDeck closes the terminal and restores the same provider conversation via session_ref. Concurrent messages to a busy session fail so the caller can resume later. For an independent investigation, omit follow-up.

Set `native_memory = true` at the root to enable provider-managed memory for regular workers. The default is false. Agentoon's own scoped notes and named conversations work either way. Use fresh tasks when comparing modes. Standalone resumption requires the original backend and memory mode. Interactive delegation can also list and resume existing direct domain conversations in a provider terminal using the saved provider ID; the memory mode must still match. Digestion runs with native memory disabled.

### Optional tools by role

Codex task and coding workers keep the native browser and computer-use tools when the bundled unified-computer-use plugin is enabled in the user's Codex config. Readers, domain workers, Ops and maintenance jobs omit it. Native desktop coordinators keep their usual Codex settings.

Coders receive paths to installed `frontend-design` and `web-design-guidelines` skills for use on demand. Discovery checks the user’s `.agents`, `.codex` and `.claude` skills directories. The debugger requires `--debug`.

Before starting Agentoon, you can supply trusted stdio MCP commands through the environment. The commands are split into arguments without shell evaluation. Keep credentials out of arguments. These integrations are optional and do not install or authenticate services.

| Environment variable | Roles | Purpose |
|---|---|---|
| `AGENTOON_DOCUMENTS_MCP` | Coordinator, task | Read linked specifications |
| `AGENTOON_RESEARCH_MCP` | Coordinator, task | Check external evidence |
| `AGENTOON_BROWSER_MCP` | Code | Verify UI interactions |

## Domain memory

At each final answer the domain agent decides whether the next person working in the folder needs to know something that code alone would miss. Keep a brief reason when it helps. Omit routine progress, obvious implementation details and duplicates. Use plain bullets without required labels, titles or length limits.

Tasks and owners record concise takeaways through the Agentoon MCP `remember` tool. Tasks write to their own scope and owners write to their domain. Pass a single string with one note per line. Each append requests the existing compaction check. Direct edits to memory files and summary state are prohibited by instruction.

```json
{"text":"Correction: equality is included at the cutoff."}
```

New direct replies containing memory edits are rejected. Older checkpoints remain readable.

Each normal note batch uses one checked OS append to the scope's raw log. Concurrent calls keep identical notes. A corrected decision belongs at the end. Line numbers and note identifiers are unnecessary. Historical edit records remain readable. New edits and removals are rejected.

A newer confirmed decision in `memory.md` takes precedence over older knowledge in that scope. Suppose a cache folder allowed reuse by filename. After finding a collision, the domain records:

```md
- Include the input hash in cache keys because different inputs can share a filename.
- Approved a one-time rebuild for this run.
- Checking whether the current rebuild can reuse older entries.
- Proposal: measure compression costs before enabling it.
```

Only the first bullet replaces the filename rule in that folder's `knowledge.md`. The open question and pending proposal stay in the same folder's `memory.md`. Keep the one-time approval there only while the rebuild is active. It does not authorize another run.

## Local Git history

Ordinary task and domain saves stay local and uncommitted. Only digestion that changes a scope’s durable knowledge can commit, and that commit includes only the changed knowledge file. Cleaning up short-term notes alone does not create a commit. Remove the obsolete `auto_commit_memory` key from older project settings.

Agentoon commits by path, leaving other files and unrelated staged edits alone. Concurrent raw notes are not included in the knowledge commit and remain visible after the captured digest prefix.

Agentoon respects Git ignore rules. If a target already has staged edits or conflicts, it saves the notes and warns that it skipped the commit for that scope. Git failures such as a missing author identity or a rejecting hook also leave the notes on disk and print a warning. Without Git or a worktree, saving works normally. Agentoon never initializes a repository or pushes.

## Digestion

Interactive and batch tasks remain discoverable after completion. Archiving requires a separate, explicitly approved command. Archived trees are excluded from discovery.

Before a move, a completion review considers each task's notes in isolation. A second pass compares candidate lessons to the exact destination's existing notes. Accepted lessons and separately labelled future work enter recent memory for ordinary digestion. Ops lessons stay in the dedicated Ops scope. Goals, raw replies and transcripts stay in the archived tree. A conflicting edit or invalid review stops the move.

`agentoon digest` checks the whole project, one isolated request per eligible scope. Each request names the scope and supplies only its own `knowledge.md` and `memory.md` as data, not inherited notes, task goals or the project map. To select one scope:

- `agentoon digest .` — project root. Promote only what applies project-wide.
- `agentoon digest miner/sec` — folder. Guidance applies only to that subtree.
- `agentoon digest tasks/filing-review/trace-acceptance` — nested task. Decisions stay with that task, not its parent or the folder it investigates.

The [digester instructions](agentoon/prompts/digest.md) ask for both complete files. Promote only confirmed lasting restrictions, reusable facts or lessons with evidence for why they matter at this scope. Preserve valid guidance, descriptions and supporting links. Never invent rules or transfer information between scopes. One-off approvals, run details, open issues and proposals are not standing policy. Keep active or unresolved details in local `memory.md`.

Agentoon calls a read-only provider CLI directly, even when workers use TermDeck. It preserves concurrent appends and refuses to overwrite conflicting edits or erase existing knowledge wholesale. The model handles meaning and condensation. Review the diff in Git.

### Per-scope compaction

```toml
[memory]
compact_after_chars = 20000
growth_chars = 10000
frequent_hours = 24
maximum_chars = 80000

[memory.scopes]
"miner/sec" = 30000
"tasks/filing-review" = 25000
```

Each Agentoon append checks that scope’s effective character count. At the threshold, Agentoon starts a background compactor with the configured digestion model. Desktop startup and project registration scan for existing oversized notes. A per-scope lock prevents simultaneous jobs. Additional notes remain visible while the model runs. Inspect `.agentoon/digests/<scope>/compaction.log` for failures. The next append or startup scan retries an oversized scope.

The automatic path only compacts short-term notes. Raw `memory.md` remains append-only; a hidden `.memory-log` in the scope stores immutable summary generations with captured byte offsets and prefix hashes. Reads combine the latest committed summary with the unconsumed UTF-8 tail. Concurrent appends remain visible and a changed or truncated prefix causes a retry. The hidden state travels with archived folders and must be retained with the raw log. Compaction leaves long-term knowledge and Git untouched. It does not reset the maximum-age clock. Repeated compactions within `frequent_hours` raise only that scope’s limit by `growth_chars`, up to the ceiling. Set growth to zero to use fixed limits. Run `agentoon memory-stats` for JSON history in Unix seconds. The local history in `.agentoon/digests` stores sizes, hashes and thresholds without note text.

Publication assumes cooperative Agentoon writers on a local POSIX filesystem. It detects observed raw-prefix and durable-knowledge edits before installation; arbitrary external edits in the final check-to-rename window and malicious parent-symlink swaps are outside this contract. If a pending knowledge installation detects a conflict, readers retain the previous summary. Restore the original durable contents and retry digestion to recover that pending generation. After an interruption following durable installation, recovery restores the memory view but does not guarantee replay of a missed Git commit or history/marker update. An interrupted reply's temporary checkpoint checks for its full framed batch after its saved byte boundary; an independent identical batch in that interval can be coalesced during recovery. Normal appends never deduplicate.

For separate promotion into durable knowledge, run `agentoon watch` in the foreground to check every minute or schedule `agentoon digest --due` externally. Restart the watcher after editing settings.

```toml
[digestion]
idle_hours = 4
daily_at = "03:00"
max_hours = 24
model = "codex:gpt-6-luna"
effort = "medium"
```

Each scope with changed notes is due at the first of these triggers.

- Its memory has been idle for four hours.
- The daily check runs at or after 03:00 local time.
- The last successful digest was 24 hours ago. Before the first digest the interval starts at the modification time of the first nonempty memory seen by the scheduler. Further edits do not restart this clock.

Omit `idle_hours` or `daily_at` to disable either trigger. The rolling interval defaults to 24 hours. Empty memory and unchanged notes retained by the last digest skip the model call. The local `.agentoon/` directory holds locks and scheduling metadata, including a timestamp and checksum per scope. Git provides the history of the Markdown files.

Fresh worker choices use the current provider catalog where available, including per-model supported efforts and folder pins. The directory lists newest eligible family members as recommendations; parents choose an exact ID and can omit effort. Saved routes remain unchanged.

The board's task activity is observational, not a timesheet. It sums only consecutive processing samples for the task's own uniquely bound TermDeck session, at most 15 seconds apart. Idle, waiting, attention and missing samples break an interval; short unobserved transitions between samples cannot be reconstructed. Unknown durations remain unset. Recent explicit milestones are retained separately from transient progress phases.

Task chat sends only on an explicit submit to the task's own or nearest coordinator, never by launching a session. Worker cards show their own history and task-bound replies, not their coordinator's unrelated transcript. A checked task-local receipt ties polling to the exact prompt and coordinator; a lost HTTP receipt is recovered from that task's reservation. Drafts are browser-local and scoped to the project root and task. If delivery is unconfirmed or the coordinator changes, inspect the terminal before explicitly clearing the reservation; clearing does not retract or resend a prompt. An in-flight send cannot be cleared.
