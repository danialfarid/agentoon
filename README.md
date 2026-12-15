# Agentoon

Agentoon runs a project task as a tree of short Codex or Claude Code sessions. The project owns the instructions, task state and knowledge. A worker can finish directly or propose independent child tasks. Agentoon validates the plan, creates folders, runs the children concurrently and gives their answers to the parent. The parent can request one follow-up round before its final answer.

## Quick start

Use Python 3.11 or newer on macOS or Linux. Install Agentoon from GitHub with `uv tool install git+https://github.com/danialfarid/agentoon.git`. For an editable install from the repository, use `uv tool install --editable .`. Install and authenticate the provider CLIs you configure. The default Serena integration uses `uvx`.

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

Every folder can have `knowledge.md` for durable rules and decisions that apply to the folder and its descendants, `memory.md` for recent notes and agentoon.toml for local overrides. Initialize folders as needed. Each task also has task.md for the goal. Use `agentoon task filing-review/trace-acceptance "Trace the acceptance check" --description "Trace acceptance checks" --kind domain --package miner/sec --model codex:gpt-6.2-sol --effort medium` to create a nested task manually. Run a manually created child by its full task name. Automatic plans create their own new children.

A coordinator receives project knowledge and the task chain. Repeat `--package` to request a separate domain worker for each folder. The coordinator supplies a focused question to each and receives only its answer. A direct `--kind domain` assignment targets exactly one folder.

For the miner/sec domain, Agentoon loads project, miner and miner/sec knowledge.md in order, then miner/sec memory.md. Keep ancestor knowledge limited to rules shared with descendants. Workers also receive the task chain, with knowledge.md followed by memory.md at each level. Only the owning domain can submit package notes, including while delegating an edit. The runner applies their edits before starting child work.

Existing scopes using mem-lt.md and mem-st.md continue to work in place. Rename each file to its new name to switch. If both names exist for the same purpose, Agentoon reports the conflict. Automatic digestion recognizes memory.md alongside knowledge.md or agentoon.toml, so unrelated standalone notes are skipped.

## Planning tasks

Create a project task with `agentoon task filing-review "Check amendment eligibility"`. For work confined to a domain, use `agentoon task miner/sec/tasks/filing-review "Check amendment eligibility"` after registering that domain. Use the same name in later commands. A domain keeps its tasks and archive under its own directory.

`task.md` holds the short assignment. Supply `--requirements` at creation or edit `desc.md` to plan the work, keeping requirements below the TOML header. The launcher accepts optional planning points and impact. A sample card follows.

```md
+++
status = "backlog"
points = 3
impact = 4
dependencies = ["check-source-times"]
+++

Compare the proposed cutoff with existing filing times.
Report any changed eligibility with evidence for each change.
```

Statuses are `backlog`, `active`, `blocked` and `done`. Points estimate work. Impact ranges from 1 to 5. Both can stay unset. The provider's reasoning effort is selected separately. Legacy tasks work without `desc.md`.

Use `agentoon tasks` for JSON records or `agentoon tasks --owner miner/sec` to limit the list to a domain. Use `--owner .` for the project. The map shows active and blocked work and counts backlog items. Done tasks remain available for iteration. The list infers working agents from task locks and checkpoints. A pending TermDeck receipt can supply a session ID for opening a terminal. Check TermDeck for live state.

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
- `description` (CLI: `--description`): a short action and subject on one line, at least two words and at most 120 characters. Do not repeat the package, paste a prompt or include private details. Agentoon stores this as `Description:` in the task’s `knowledge.md`. Top-level task descriptions are optional.

Tabs use the assigned or inherited package and the current task description. For `.` or unscoped work, the launcher project name is the default. Use a description such as `Agentoon · Label worker tabs` to identify a different project. Older tasks without descriptions use a readable form of their original name, never the goal text. Existing plans, interrupted delegations and named follow-ups keep their original names.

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

The default kind is task. It coordinates decisions and writes self-contained child goals. A domain worker inspects its package through read-only Serena, decides behavior and specifies exact changes. A code worker implements and verifies the request using coding-standards.md and project-wide Serena for caller and refactoring support. It receives the task brief and project rules. Use `--kind code` for direct coding assignments. Outside the TermDeck launcher, pass `--write` to enable requested source edits and Serena refactoring. Use `--debug` for explicitly authorized debugging. Set tools.debugger to your debugger's stdio command and arguments. The supplied command uses a local Node installation of mcp-debugger. Debugging runs real code.

The direct backend uses Codex exec and Claude print sessions. Domain conversations persist for named follow-ups. Coordinators and code workers are ephemeral by default. The runner supplies the scoped prompt, limits automatic project guidance and keeps raw tool activity out of the parent's prompt. Provider tools and platform instructions can still add context. Package selection is a context boundary. A writable worker has project-level access. Serena can create its project configuration and index under .serena even when inspecting code.

Set `backend = "termdeck"` with a running local deck to use its MCP server. The executable must support `termdeck mcp`. Agentoon checks `AGENTOON_TERMDECK` first, then `tools.termdeck` in the project root’s `agentoon.toml`, then `termdeck` on PATH. For example:

```toml
[tools]
termdeck = "~/bin/termdeck"
```

Agentoon checkpoints the TermDeck session ID and prompt stamp in `.termdeck.json`. Before closing the terminal it saves the raw answer and a separate `.*.agent.json` receipt for that turn containing the TermDeck `session_id`, provider `agent_session_id`, route and, when captured to a file, trace path. TermDeck hosts interactive provider terminals and may supply additional tools. Set AGENTOON_CODEX_BASE_URL to an existing loopback HTTP proxy if using one.

For an interrupted interactive `delegate`, reissue the identical unfinished named domain request on stdin with the original coordinator name, `--write` and permission settings. Agentoon checks the saved domain session, goal and scope, then reuses the domain plan and child checkpoints. Older requests lack a permission checkpoint; verify the original flags before retrying. Use a named follow-up for a completed domain, not a repeated name.

If a stamped wait times out and an idle session has a later final, Agentoon stops without taking that answer or closing the terminal. The coordinator must inspect the reported `.termdeck.json` and session transcript. An intervening message can put the final under another prompt. Only after verifying the exact continuation and its answer in the same session, replace just `since` in the pending receipt with that continuation’s original TermDeck prompt stamp, including the prompt mark. Never substitute a bare timestamp or an unrelated answer. If uncertain, leave the receipt intact and stop. Otherwise reissue the approved request as above.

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

The task-level `memory` field is separate. Return `"memory_updates":[]` when there is nothing useful to record for the domain. For example, a domain can answer with these edits.

```json
{
  "answer": "The cutoff is inclusive.",
  "memory_updates": [
    {"op": "add", "text": "- Include equality at the cutoff to match live ingestion."},
    {"op": "update", "old": "- Use the sample calendar for fixtures.", "text": "- Use the exchange calendar to cover holidays."},
    {"op": "remove", "old": "- Check which calendar to use."}
  ]
}
```

Agentoon applies the batch to the owning folder's `memory.md` under a lock. Updates and removals require one exact line match. A stale or ambiguous edit stops the batch. Review the saved reply against the current notes, correct it and resume.

A newer confirmed decision in `memory.md` takes precedence over older knowledge in that scope. Suppose a cache folder allowed reuse by filename. After finding a collision, the domain records:

```md
- Include the input hash in cache keys because different inputs can share a filename.
- Approved a one-time rebuild for this run.
- Checking whether the current rebuild can reuse older entries.
- Proposal: measure compression costs before enabling it.
```

Only the first bullet replaces the filename rule in that folder's `knowledge.md`. The open question and pending proposal stay in the same folder's `memory.md`. Keep the one-time approval there only while the rebuild is active. It does not authorize another run.

## Local Git history

Ordinary task and domain saves stay local and uncommitted. Only digestion that changes a scope’s durable knowledge can commit. That one commit includes the changed knowledge file and the short-term memory file only if digestion changed it too. Cleaning up short-term notes alone does not create a commit. Remove the obsolete `auto_commit_memory` key from older project settings.

Agentoon commits by path, leaving other files and unrelated staged edits alone. The commit contains the resulting contents of the digest files, not just individual lines. If new notes arrive while digesting, Agentoon defers a commit that would include those concurrent appends.

Agentoon respects Git ignore rules. If a target already has staged edits or conflicts, it saves the notes and warns that it skipped the commit for that scope. Git failures such as a missing author identity or a rejecting hook also leave the notes on disk and print a warning. Without Git or a worktree, saving works normally. Agentoon never initializes a repository or pushes.

## Digestion

Interactive and batch tasks remain discoverable after completion. Archiving requires a separate, explicitly approved command. Archived trees are excluded from discovery.

Before a move, a completion review considers each task's notes in isolation. A second pass compares candidate lessons to the exact destination's existing notes. Accepted lessons and separately labelled future work enter recent memory for ordinary digestion. Ops lessons stay in the dedicated Ops scope. Goals, raw replies and transcripts stay in the archived tree. A conflicting edit or invalid review stops the move.

`agentoon digest` checks the whole project, one isolated request per eligible scope. Each request names the scope and supplies only its own `knowledge.md` and `memory.md` as data, not inherited notes, task goals or the project map. To select one scope:

- `agentoon digest .` — project root. Promote only what applies project-wide.
- `agentoon digest miner/sec` — folder. Guidance applies only to that subtree.
- `agentoon digest tasks/filing-review/trace-acceptance` — nested task. Decisions stay with that task, not its parent or the folder it investigates.

The [digester instructions](agentoon/digestion.py) ask for both complete files. Promote only confirmed lasting restrictions, reusable facts or lessons with evidence for why they matter at this scope. Preserve valid guidance, descriptions and supporting links. Never invent rules or transfer information between scopes. One-off approvals, run details, open issues and proposals are not standing policy. Keep active or unresolved details in local `memory.md`.

Agentoon calls a read-only provider CLI directly, even when workers use TermDeck. It preserves concurrent appends and refuses to overwrite conflicting edits or erase existing knowledge wholesale. The model handles meaning and condensation. Review the diff in Git.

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
