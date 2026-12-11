# Kiro payloads — written from Kiro's own code and documentation, NOT recorded

Every file here was written by hand, not handed over by a Kiro session: Kiro CLI runs no turn before
its sign-in ("Not logged in. Set the KIRO_API_KEY environment variable or run `kiro-cli login`
first.") and takes no model of ours, and there is no Kiro account to sign in with (HK-7.35, decision
HK-D22 — the exception HK-D14 made for Cursor).

Sources, read 2026-12-02:
- the agent engine Kiro CLI 3.8.1 carries inside its binary (a zstd frame holding a tar of `bun`,
  `tui.js` and `node_modules/@kiro/agent/dist/server/acp-server.js`): `buildHookInput` gives every
  payload `session_id`, `hook_event_name` and `cwd`, adds `prompt` on `UserPromptSubmit`,
  `tool_name` and `tool_input` on the tool events, `tool_response` on `PostToolUse` — the text the
  tool answered, a string — and `reason` on `SessionEnd`; the tools' input schemas there give
  `execute_bash`'s `command`, `fs_write`'s and `fs_append`'s `path` and `text`, `str_replace`'s
  `path`, `oldStr`, `newStr`, `replace_all`, and `read_file`'s `path`; an MCP tool is named
  `mcp_` and `<server>_<tool>` lowercased with `-` turned into `_`;
- kiro.dev/docs/hooks, hooks/types, hooks/actions and cli/v3/hooks-migration (updated
  2026-11-15…2026-11-30), which agree with the code where they say anything.

What neither shows is not guessed beyond that: the ids, the text each tool answers with, whether a
relative `path` reaches a hook as the model gave it (`after-append` and `after-read` take it so).
`/work/cwd` is the session's directory, as in the recorded payloads of the other agents.

When a Kiro session can be run, record its payloads with a hook that saves its stdin, replace these
files, and take the "not checked live" mark off the profile (`src/adapters/claude_kiro.rs`,
`UNVERIFIED`).
