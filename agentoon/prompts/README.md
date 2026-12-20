# Project prompts

Open **Settings → Project prompts**. Select a Markdown file to compare the bundled text with the current project override. Save writes a single file under `.oo/prompts/` at the project root (legacy projects use `.agentoon/prompts/`). **Use default** removes that override. Other projects and the bundled defaults stay unchanged. Changes apply on the next launch. Keep template variables such as `$limit`. Use `$$` for a literal dollar sign. HTML comments stay in the file and are omitted from the request.

## Desktop request roles

Desktop and command-line roles share [engineering guidance](common.md). Desktop roles also receive [Agentoon questions and replies](request-replies.md). The project root and every registered folder use the same expert role.

| Role | Additional instructions |
|---|---|
| Expert | [domain](domain.md), [routing](domain-routing.md), [requests](requests.md), [memory](memory.md) |
| Reader | [reader](reader.md) |
| Coder | [code](code.md) and the project’s coding standards |
| DevOps | [operations](operations.md) |
| UX | [ux](ux.md) and installed design skills |
| Browser | [browser](browser.md) and local Playwright paths |

Desktop requests start with the Agentoon tools for their role. Codex receives [direct call syntax](mcp-codex.md) and signatures generated from MCP registrations in its developer instructions. Claude loads the Agentoon server's native tool schemas up front. Codex launches with the user’s configured tools. Readers work read-only, starting in their domain and following relevant dependencies. Search defaults to their domain. Explicit file reads can use a path such as `project:shared/models.py`. They report findings to their requester. Only experts decide which lessons to save. Managed Codex requests use Agentoon’s `ask` for questions. The proxy omits native messaging tools and exposes computer-use tools only to the browser specialist. Other MCP servers keep their own loading behavior.

Desktop experts use the project's `[prompt].exclude` settings. With `discover_symbols` they can locate Python definitions, calls and imports across the project. The tool reports names, project-relative paths and owning domains. It matches names syntactically and does not resolve aliases or dynamic dispatch. They request file inspection through readers and send results through `final_answer`. Experts can locate other open experts in the same request tree with `list_requests(domain="miner/sec")` and ask them directly by ID. The receiving expert uses `answer_question` with the supplied question ID. Its final result still goes to its original requester. A handoff needs no progress message. Only domain experts receive the request directory and memory tools. Every role can consult UX and Browser. Only experts can delegate domain, reader, coder and DevOps work. Brief decisions and lessons go through `remember`. The [compact](compact.md) and [digest](digest.md) jobs manage the stored notes separately.

The relay places role instructions in Codex developer messages and Claude system blocks. Provider guidance lives in [codex.md](codex.md) and [claude.md](claude.md). [permissions.md](permissions.md) and the selected mode supply permission guidance. CLI flags control actual permissions.

The project’s root `AGENTS.md` precedes knowledge and memory at user priority. Domain conversations also receive their requester chain’s notes. Sibling notes stay separate. The domain outline and request directory come last. The older coordinator, task, plan and completion templates support standalone runs.

## Reviewing provider updates

From the project root run `agentoon prompts check` after a CLI upgrade. Add `codex` or `claude` to check one provider. Use `--accept` for the initial capture or to replace an inspected baseline. No proxy request triggers this check. The command compares normalized provider instructions and static permissions for the installed CLI with the saved originals, and includes the currently selected replacement text in the comparison.

The snapshots live at `.agentoon/prompts/original-codex.md` and `.agentoon/prompts/original-claude.md`. They use isolated noninteractive CLI launches with a local-only capture endpoint. Headers, billing identifiers, user content, tool schemas, writable paths and command history are outside this comparison. Interactive sessions can have additional context. An upgrade never edits the abridgments automatically.

Use `agentoon show NAME --original` and `agentoon show NAME --verbose` for local worker previews. Protect this output as private project data. Start a new session to test edited instructions. The standalone board must stay running while its relay serves external terminals.
