# Devin payloads — written from the documentation, NOT recorded, but for the session's start and end

`session-start.json` and `session-end.json` were RECORDED (2026-12-07, Devin CLI 3000.16.11, by a hook
that saved its stdin): `devin acp` runs the `SessionStart` hooks on an ACP `session/new` and the
`SessionEnd` hooks when its input closes, with no sign-in. Neither carries `cwd`; the session id is the
one `session/new` answers with.

Every other file here was written by hand, not handed over by a Devin session: Devin CLI takes no turn
before its sign-in ("Login canceled") and takes no model of ours without an air-gapped licence, and there
is no Devin account to sign in with (HK-7.35, decision HK-D22 — the exception HK-D14 made for Cursor).

Sources, read 2026-12-02 from Devin CLI 3000.16.11 (`share/devin/docs` in its archive):
- `extensibility/hooks/overview.mdx` and `lifecycle-hooks.mdx` — event names, `session_id` and
  `prompt_id` on every event (`prompt_id` absent before the first prompt), `prompt`, `tool_name`,
  `tool_input` (`exec`'s `command` and `shell_id`), `tool_response` as `{success, output, error}`,
  `stop_hook_active`, `source`, `reason`;
- the strings of the `devin` binary — the payload's field names (`cwd`, `tool_use_id` beside the
  documented ones) and the input of `edit` (`file_path`, `old_string`, `new_string`, `replace_all`);
  `read` and `write` are taken to name their file `file_path` as `edit` does.

What neither shows is not guessed beyond that: the key order, `transcript_path` and its form, the
`reason` values of `SessionEnd`, what `output` holds for each tool. Ids are placeholders; `/work/cwd`
is the session's directory, as in the recorded payloads of the other agents.

When a Devin session can be run, record its payloads with a hook that saves its stdin, replace these
files, and take the "not checked live" mark off the profile (`src/adapters/claude_devin.rs`,
`UNVERIFIED`).
