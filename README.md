# Agentoon

Agentoon runs a project task as a tree of short Codex or Claude Code sessions. The project owns the instructions, task state and knowledge. A worker can finish directly or propose independent child tasks. Agentoon validates the plan, creates folders, runs the children concurrently and gives their answers to the parent. The parent can request one follow-up round before its final answer.

## Quick start

Use Python 3.11 or newer on macOS or Linux. Install Agentoon from GitHub with `uv tool install git+https://github.com/danialfarid/agentoon.git`. For an editable install from the repository, use `uv tool install --editable .`. Install and authenticate the provider CLIs you configure.

From a target project directory, run the following with Agentoon on PATH, or pass `--root /path/to/project` before the command.

```sh
agentoon init
agentoon package miner
agentoon package miner/sec
agentoon levels miner/sec
agentoon task filing-review "Identify which amendments are visible at the supplied cutoff" --package miner/sec --model codex:gpt-6.3-astra --effort high
agentoon show filing-review
agentoon run filing-review
```

Package directories must exist. `init` creates the root settings, a customizable coding-standards.md, the root memory pair and tasks/. It preserves existing standards and memory. Edit the root settings to match your available models. `show` previews Agentoon's part of the first prompt without starting a provider.

## Two-column task board

Agentoon bundles the Planner board source and assets; no sibling Planner checkout or extra is needed for the Markdown task board. The standalone Planner checkout, service and database remain independent. The optional `legacy-planner` extra supplies dependencies for the bundled legacy server and storage modules; the Agentoon board does not run those flows.

Run `agentoon board` from a configured repository and open [the local board](http://127.0.0.1:8540). Use `--port` for the board and `--termdeck-port` for a separate TermDeck instance. Agentoon requires `termdeck-agents`. For the local workspace integration, install the two sibling checkouts together with `uv tool install --editable . --with-editable ../termdeck` from Agentoon and run TermDeck from that checkout. The board listens on loopback.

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
- **Start** opens an interactive coordinator in TermDeck. Choose model and reasoning effort separately. The coordinator can fill missing planning values through `update_work(size=…, impact=…)`. Explicit estimates take priority. A coordinator or domain can call `create_subtask(name, description, goal, size=…, impact=…)` to plan work without dispatching it. An approved children plan launches workers and can include size and impact.
- **Needs attention** lists structured `ask_user` requests. Select an option or type an answer. Blocking requests end the worker’s current turn. A nonblocking request allows the worker to continue independent work. Only blocking questions release the execution slot. The runner sends the answer to the same session before accepting completion. An interrupted or unconfirmed delivery needs terminal inspection before retrying. The board is for trusted local users.
- **Memory** shows sizes, effective thresholds and the timestamped history of compactions and digestions. The board can browse tasks while TermDeck is offline. Start the service to launch agents.

Run `agentoon prompts` for the editable Markdown directory. See [prompt order and per-role exceptions](agentoon/prompts/README.md).

## Launching tasks in TermDeck

Run `agentoon termdeck` in the project directory with the local TermDeck server running. This initializes missing Agentoon settings, registers the project and prints its URL. Supply `--port` for a different server. With the Agentoon launcher in TermDeck, refresh the project and choose **+ → New Agentoon task**. The menu entry appears in worktrees with an `agentoon.toml`. Make sure `agentoon` is on the login shell PATH.

Enter a name and description, check the folder and choose Codex or Claude. The launcher opens a normal interactive terminal in a group named after your task. Leaving the model ID empty uses the selected agent's default. The launcher remembers your choices per project directory in this browser. Workspace edits uses Codex workspace-write or Claude acceptEdits. Full access gives the coordinator and approved coding workers permission to run commands outside the project without approval.

The first prompt asks the coordinator to interview you about the goal, implementation choices, constraints and verification. It asks the coordinator to record decisions and outstanding questions in the task’s memory.md and wait for approval of a plan. The launcher starts no workers. This approval step is a conversation instruction. The coordinator has the usual tools and permissions of a native TermDeck terminal. Agentoon’s worker prompt filtering applies to delegated workers only.

Once a plan is approved, the coordinator can use `agentoon delegate NAME --list` to inspect the project overview, domain directory, resumable agents and routing instructions, and pipe a JSON children plan to `agentoon delegate NAME` in that terminal. Include `--write` for approved coding work. Submitting a plan dispatches it immediately. The coordinator runs the plan and opens native Codex or Claude terminals in its TermDeck project and worktree, titled by scope and purpose, for example `miner/sec/filings · Verify acceptance times`. The full task path remains the stable ID in context, the map and task records. Workers do not run nested Agentoon commands. Pass both `--write` and `--permission full-access` for approved unrestricted coding; neither flag elevates a delegated domain or task worker. The coordinator receives the answers in its original conversation. Use the child and follow-up formats below. The standalone `agentoon run` workflow still starts batch work immediately.

## Prompt filtering

Worker terminals receive only the assignment, follow-up or child answers. A temporary loopback relay adds Agentoon guidance and scoped context once per model request, even without verbose logging or exclusions. It inserts a user message after Codex's leading system and developer items, or a text block at the start of Claude's first user message, before environment and assignment text. Project text stays at user priority.

For Codex workers the relay derives a stable upstream `session-id` and `prompt_cache_key` from the project, model, worker role, owning scope and ordered paths of shared guidance and memory. Two domain workers for the same package can share routing across tasks. A subpackage or a code worker has its own key. Ops uses its dedicated scope. Individual task paths, goals, task notes and file contents stay out of the key. Editing a file preserves routing, while adding or removing a shared guidance path changes it. Only matching prompt prefixes are eligible for reuse.

The CLI thread, provider conversation, tools, turn state and message history remain independent. Claude requests retain their original cache settings. Set `codex_shared_cache = false` under `[prompt]` to keep Codex's original identifiers. The optional trace field `cache_scope` identifies the routing group. It does not measure a cache hit or cost savings.

The relay filters matching CLI context before insertion. These are the defaults for new projects. Remove a name to keep that section, or set `exclude = []` to disable filtering, not context delivery.

```toml
[prompt]
codex_shared_cache = true
exclude = ["git_status", "command_history", "skills", "delegation", "model_catalog", "coordinator_tools"]
```

| Setting | Recognized context removed |
| --- | --- |
| git_status | Claude's automatically attached status snapshot, including branch, file list and recent commits |
| command_history | Codex's previously approved prefix list. Actual permissions and approval policy remain in effect. |
| skills | Codex's local skills catalog. Keep it for workers that rely on skill discovery. |
| delegation | Codex's native team introduction, collaboration namespace and agent model selector. Agentoon schedules workers. |
| coordinator_tools | Codex tool definitions and deferred listings for tool-free requests such as digestion. Workers with Ops retain their tools. |
| model_catalog | Claude's model list, client platforms and fast mode description |

Other prompt content, including Agentoon goals, domain memory, permissions, tool results and unrecognized formats, stays intact. CLI changes can alter what matches. Compare a fresh baseline with the filtered request before assuming a saving. Byte counts are serialized request sizes and do not measure billing.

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

Every folder can have `knowledge.md` for durable rules and decisions that apply to the folder and its descendants, `memory.md` for recent notes and agentoon.toml for local overrides. Initialize folders as needed. Each task also retains task.md for the original assignment and replay; the board uses the brief in task.yaml when available. Use `agentoon task filing-review/trace-acceptance "Trace the acceptance check" --description "Trace acceptance checks" --kind domain --package miner/sec --model codex:gpt-6.2-sol --effort medium` to create a nested task manually. Run a manually created child by its full task name. Automatic plans create their own new children.

A coordinator receives project knowledge and the task chain. Repeat `--package` to request a separate domain worker for each folder. The coordinator supplies a focused question to each and receives only its answer. A direct `--kind domain` assignment targets exactly one folder.

For the miner/sec domain, Agentoon loads project, miner and miner/sec knowledge.md in order, then miner/sec memory.md. Keep ancestor knowledge limited to rules shared with descendants. Workers also receive the task chain, with knowledge.md followed by memory.md at each level. Only the owning domain can submit package notes, including while delegating an edit. The runner applies their edits before starting child work.

Existing scopes using mem-lt.md and mem-st.md continue to work in place. Rename each file to its new name to switch. If both names exist for the same purpose, Agentoon reports the conflict. Automatic digestion recognizes memory.md alongside knowledge.md or agentoon.toml, so unrelated standalone notes are skipped.

### Sibling checkouts

List individual sibling directory names under `[tools]` in the coordinating project's `agentoon.toml`, for example `sibling_sources = ["planner"]`. Select that source with `"packages":["@planner"]`. The delegate directory lists configured choices. Names resolve to direct, non-symlinked siblings of the project.

The terminal stays in the coordinating project. The selected checkout is supplied as source context. Writable coders receive that directory through `--add-dir`; read-only Claude workers receive it for native reads. Readers resolve excerpts there. The coordinating project keeps its own standards, tasks and sibling notes in local storage. Notes for `@planner` live under `.agentoon/sources/planner/`. This hidden folder is outside automatic digestion.

Child tabs show a short action such as `Fold finished cards`. Session details include the role and source. Put files, symbols, edits and checks in the assignment. The API context supplies the standing rules and selected source root.

### Reader role and progress

Use `kind: "reader"` with one package and a goal naming the package-relative files and question. For example, ask a reader in `miner/sec` to locate retry messages in `logs/filings.log` and cite the relevant lines. A reader gets project rules, its own notes and the brief. Agentoon exposes a read-only excerpt tool and a progress tool. The reader cannot delegate or change package notes.

`read_excerpt` scans one UTF-8 file by line or literal match. It returns numbered excerpts up to 500 characters per line and 6,000 characters per call. Hidden paths, symlinks, Agentoon task storage, binary data and lines over 4 MiB are excluded. Use Ops for host access. A reader works on local files.

Agentoon reports queued, working, waiting and review phases automatically. A worker can call `update_work(status=…)` for a milestone of up to 160 characters. The latest status is stored separately from memory and appears in `agentoon tasks` under working agents during a run.

## Planning tasks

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

The parent chooses **both** a `provider:ID` model and a named reasoning effort for every new child, including nested tasks and code workers. Consider complexity, risk, investigation and verification needs. Named follow-ups take only `follow-up` and `goal`.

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

The default kind is task. It coordinates decisions and writes self-contained child goals. A domain worker reviews the relevant source, decides behavior and specifies edits and checks. A reader can gather evidence across a larger set of files. A code worker implements and verifies the request using coding-standards.md. Inspect files normally with shell and `rg` where available, or Claude native Read, Grep and Glob. Use Reader for targeted evidence. Use `--kind code` for direct coding assignments. Outside the TermDeck launcher, pass `--write` to enable requested source edits. Use `--debug` for explicitly authorized debugging. Set tools.debugger to your debugger's stdio command and arguments. The supplied command uses a local Node installation of mcp-debugger. Debugging runs real code.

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

Use Agentoon Ops directly for routine work. A task or domain can instead assign one `kind: "ops"` worker for coordination or diagnosis. Use an action name such as `ops-plan-rebuild`, a description such as `Ops · Plan rebuild capacity`, an explicit model and effort, and a self-contained goal without packages. Give it the workload requirements. Its context contains shared project rules, the Ops guide, optional host guidance in `~/.config/agentoon/ops/knowledge.md`, project Ops notes in `.agentoon/ops/` and its own notes. Keep package-specific paths with the owning domain.

The TermDeck launcher attaches the MCP server to new interviews. Full-access interviews have operational tools. For delegated workers only code and Ops receive the complete server with both `--write` and `--permission full-access`. Others get local capacity queries. A complete server can run arbitrary commands as the current user. Task ownership separates cooperative callers using the same account. A memory cap is sampled, and a command can still write to disk or use the network.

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

Coordinator and domain prompts list domain paths, task paths and completed domain agents that the caller can resume. Where a folder restricts model selection, the directory includes the allowed model names. Give a new agent a unique `name`. A related question uses `follow-up` alone to address the original agent. Supplying both fields is an error.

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

## Domain memory

At each final answer the domain agent decides whether the next person working in the folder needs to know something that code alone would miss. Keep a brief reason when it helps. Omit routine progress, obvious implementation details and duplicates. Use plain bullets without required labels, titles or length limits.

Use the task-level `memory` field in a final answer or plan, or call `update_work` during the run. The MCP call can combine a milestone and memory notes in one request. Use `scope: "domain"` only as an owning domain. Its default is the current task.

```json
{"status":"Comparing both cutoff rules","memory":["Correction: equality is included at the cutoff."],"scope":"domain"}
```

A final response can also include new domain notes.

```json
{"answer":"The cutoff is inclusive.","memory_updates":[{"op":"add","text":"- Include equality to match live ingestion."}]}
```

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

The watcher checks character counts independently for each scope. If digestion is due, it takes priority. Otherwise, a full scope receives a short-term-only compaction. Raw `memory.md` remains append-only; a hidden `.memory-log` in the scope stores immutable summary generations with captured byte offsets and prefix hashes. Reads combine the latest committed summary with the unconsumed UTF-8 tail. Concurrent appends remain visible and a changed or truncated prefix causes a retry. The hidden state travels with archived folders and must be retained with the raw log. Compaction leaves long-term knowledge and Git untouched. It does not reset the maximum-age clock. Repeated compactions within `frequent_hours` raise only that scope’s limit by `growth_chars`, up to the ceiling. Set growth to zero to use fixed limits. Run `agentoon memory-stats` for JSON history in Unix seconds. The local history in `.agentoon/digests` stores sizes, hashes and thresholds without note text.

Publication assumes cooperative Agentoon writers on a local POSIX filesystem. It detects observed raw-prefix and durable-knowledge edits before installation; arbitrary external edits in the final check-to-rename window and malicious parent-symlink swaps are outside this contract. If a pending knowledge installation detects a conflict, readers retain the previous summary. Restore the original durable contents and retry digestion to recover that pending generation. After an interruption following durable installation, recovery restores the memory view but does not guarantee replay of a missed Git commit or history/marker update. An interrupted reply's temporary checkpoint checks for its full framed batch after its saved byte boundary; an independent identical batch in that interval can be coalesced during recovery. Normal appends never deduplicate.

Run `agentoon watch` in the foreground to check every minute or schedule `agentoon digest --due` externally. Initialization and task execution leave scheduling to you. Restart the watcher after editing settings.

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

Fresh worker choices use the current provider catalog where available, including per-model supported efforts and folder pins. The directory lists newest eligible family members as recommendations; parents must still choose an exact ID and effort. Saved routes remain unchanged.

The board's task activity is observational, not a timesheet. It sums only consecutive processing samples for the task's own uniquely bound TermDeck session, at most 15 seconds apart. Idle, waiting, attention and missing samples break an interval; short unobserved transitions between samples cannot be reconstructed. Unknown durations remain unset. Recent explicit milestones are retained separately from transient progress phases.

Task chat sends only on an explicit submit to the task's own or nearest coordinator, never by launching a session. Worker cards show their own history and task-bound replies, not their coordinator's unrelated transcript. A checked task-local receipt ties polling to the exact prompt and coordinator; a lost HTTP receipt is recovered from that task's reservation. Drafts are browser-local and scoped to the project root and task. If delivery is unconfirmed or the coordinator changes, inspect the terminal before explicitly clearing the reservation; clearing does not retract or resend a prompt. An in-flight send cannot be cleared.
