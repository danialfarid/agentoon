# Project prompts

Open **Agentoon settings → Prompts**. Select a Markdown file to compare the bundled text with the current project override. Save writes a single file under `.agentoon/prompts/` at the project root. **Use default** removes that override. Other projects and the bundled defaults stay unchanged. Changes apply on the next launch. Keep template variables such as `$limit`. Use `$$` for a literal dollar sign. HTML comments stay in the file and are omitted from the request.

## Desktop request roles

All roles receive [common](common.md). The project root and every registered folder use the same domain role.

| Role | Additional instructions |
|---|---|
| Domain | [domain](domain.md), [requests](requests.md), [memory](memory.md) |
| Reader | [reader](reader.md) |
| Coder | [code](code.md) and the project’s coding standards |
| DevOps | [operations](operations.md) |

Agentoon exposes tool names, arguments and descriptions through MCP. Only domains receive the request directory and memory tools. Specialist prompts omit delegation guidance. Brief decisions and lessons go through `remember`. The [compact](compact.md) and [digest](digest.md) jobs manage the stored notes separately.

The relay places role instructions in Codex developer messages and Claude system blocks. Provider guidance lives in [codex.md](codex.md) and [claude.md](claude.md). [permissions.md](permissions.md) and the selected mode supply permission guidance. CLI flags control actual permissions.

The project’s root `AGENTS.md` precedes knowledge and memory at user priority. Domain conversations also receive their requester chain’s notes. Sibling notes stay separate. The domain outline and request directory come last. The older coordinator, task, plan and completion templates support standalone runs.

## Reviewing provider updates

From the project root run `agentoon prompts check` after a CLI upgrade. Add `codex` or `claude` to check one provider. Use `--accept` for the initial capture or to replace an inspected baseline. No proxy request triggers this check. The command compares normalized provider instructions and static permissions for the installed CLI with the saved originals, and includes the currently selected replacement text in the comparison.

The snapshots live at `.agentoon/prompts/original-codex.md` and `.agentoon/prompts/original-claude.md`. They use isolated noninteractive CLI launches with a local-only capture endpoint. Headers, billing identifiers, user content, tool schemas, writable paths and command history are outside this comparison. Interactive sessions can have additional context. An upgrade never edits the abridgments automatically.

Use `agentoon show NAME --original` and `agentoon show NAME --verbose` for local worker previews. Protect this output as private project data. Start a new session to test edited instructions. The standalone board must stay running while its relay serves external terminals.
