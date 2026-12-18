# Agentoon prompt order

Run `agentoon prompts` to locate this directory. Edit the Markdown here to change the next generated prompt. The Python entry point is `Runner.context_prefix`. The relay freezes that text for one invocation, including its tool calls. Check the result with `agentoon show NAME` or local `agentoon show NAME --verbose`. An installed package upgrade can replace local edits.

## Worker requests

Agentoon keeps provider permissions and system instructions intact. Codex also reads `worker.md` as model instructions. The relay inserts the following user-level sections after leading provider instructions, before the assignment and changing conversation.

| Order | Section | Source |
|---|---|---|
| 1 | Common rules, recording notes, final response | `common.md`, `memory.md`, `response.md` (direct JSON) or `completion.md` (TermDeck MCP) |
| 2 | Interactive questions | `question.md` for TermDeck |
| 3 | Role and edit scope | `task.md`, `domain.md`, `reader.md` or `code.md`. Code also uses `edit.md` or `inspect.md` and optionally `debug.md` |
| 4 | Specialist guidance | Code gets the project’s coding standards. Ops gets `operations.md` and optional local host guidance |
| 5 | Long-term knowledge | Root then relevant ancestor folders, outermost first |
| 6 | Short-term notes | Domain’s own notes, then shared task notes and each task’s knowledge, memory and requirements in order |
| 7 | Project directory and changing context | Selected sibling source root for domain and code workers, domain descriptions and complexity, other active or blocked top-level tasks, resumable conversations and other project context |
| 8 | Task context | Task path and packages, then `synthesis.md` when reviewing child answers |
| 9 | Delegation when allowed | `plan.md` (direct) or `submit.md` (TermDeck), then `routing.md` and any required initial domain consultation |
| 10 | Model list for delegators | Codex and Claude model IDs, supported efforts and scope restrictions. Omitted for code, Ops, reader, final answers and tasks at maximum depth |
| 11 | Specific assignment | Original goal and child answers |

Reader receives root rules, its own notes and the source package. Ops receives root rules, local Ops knowledge and memory, and its own task. Both skip the map and routing. Code omits domain short-term notes. The project’s `coding-standards.md` is initialized from the template here. Status messages and questions stay outside the map. The full CLI map remains available for inspection.

These are ordered text sections, not independent cache entries. Changing early text can affect reuse of everything after it. A shared routing key is not proof of a cache hit.

## Other requests

The coordinator gives the domain a goal and acceptance criteria. The domain inspects sources and makes design choices before sending a coder a short list of files, symbols, changes and checks. It chooses an explicit medium-or-higher effort route for that work, preferring Terra high if the actual catalog and scope allow it. This is prompt guidance. The router still validates the parent's explicit choices. The coder reports discrepancies for domain review.

The board launches an interactive coordinator with `coordinate.md`, scoped knowledge and notes, then `routing.md` and the model list immediately before the task brief. TermDeck’s separate + menu has its own initial interview bootstrap. The launcher is outside the worker relay.

The watcher uses `compact.md` for short-term compaction and `digest.md` for isolated promotion. Archive review uses `extraction.md` then `selection.md`. These jobs do not receive the worker map or parent conversation.

Keep JSON field names and the template variables in `plan.md` (direct) or `submit.md` (TermDeck), then `coordinate.md` intact. The schemas, permissions, model selection and the folder boundaries are enforced in code.
