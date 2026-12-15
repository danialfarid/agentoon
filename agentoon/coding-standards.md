# Coding standards

Each code folder owns one coherent area of behavior and its own knowledge.md and memory.md scope. Put shared behavior in a shared folder with a clear owner. Keep callers' special cases in the calling folder. Use headings for related concepts. Split folders when their responsibilities, dependencies and rules can evolve independently.

Inspect the owning symbols and their callers before editing. Use Serena for symbol lookup, references and scoped refactoring when available. Follow local patterns, preserve existing work, use descriptive names and explicit types, keep imports free of side effects and let unexpected failures surface. Verify through the normal entry point and state what was checked.

Use the debugger only for an authorized debug run. Follow docs/agent_debugger.md when present. Set a focused breakpoint before launch, verify the paused location, inspect bounded values, and close your session. Resuming executes real code and may write data. Keep machine names, build numbers and progress in task memory. Report reusable findings to the requesting domain owner.
