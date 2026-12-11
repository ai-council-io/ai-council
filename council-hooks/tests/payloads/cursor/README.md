# Cursor payloads — written from the documentation, NOT recorded

Every file here was written by hand from Cursor's hook documentation (https://cursor.com/docs/hooks,
read 2026-11-25), not handed over by a Cursor session: Cursor runs no hook before its sign-in and takes
no fake model, and there is no Cursor account to sign in with (HK-6.5, decision HK-D14). This is the
one exception to "a fixture is what the agent itself sent".

What the documentation does not show is not guessed: the input of the `Read` and `Write` tools on
`postToolUse`, the name `afterMCPExecution` gives an MCP tool (bare, or with `MCP:` as on
`preToolUse`), the order of keys. Values (ids, version, paths) are placeholders; `/work` is the session's
directory and `/home` the person's home, as in the recorded payloads of the other agents.

When a Cursor session can be run, record its payloads with a hook that saves its stdin, replace these
files, and take the "not checked live" mark off the adapter (`src/adapters/cursor.rs`, `UNVERIFIED`).
