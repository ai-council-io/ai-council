# Trae 3.6.24 — hook payloads from its documentation and code, NOT recorded

Written 2026-12-02 (HK-7.35, part 7, decision HK-D23) from TRAE's "Hook configuration reference"
(docs.trae.ai/ide/hook-configuration-reference, updated 2026-11-06) and the field and struct names in
the agent Trae 3.6.24 carries (`resources/app/modules/ai-agent/libai_agent.so`, `libharness.so`). Trae
runs no turn before its sign-in, so no hook of it has run here; these files say what the documentation
and the code say Trae hands a hook, and are replaced by recorded ones once a session can run.

What each rests on:

- the common fields `session_id`, `cwd`, `hook_event_name`, `workspace_roots`, the prompt's `prompt`,
  `source` at the session's start, `tool_use_id`, `tool_name`, `llm_tool_name`, `tool_input`,
  `tool_response`, and the Stop event's `stop_hook_active`, `loop_count`, `last_assistant_message` —
  the documentation, and the input builder's field list in the binary;
- the standardized tool names `RunCommand`, `Read`, `Write`, `Edit` and `mcp__<server>__<tool>` — the
  documentation's tool table;
- `tool_input.command` of `RunCommand` — the documentation's example hook; `file_path` of `Read`,
  `Write` and `Edit` — the agent's parameter structs (`EditParams` with `old_string`, `new_string`,
  `replace_all`; the Edit tool's own answer names `{{ file_path }}`), not the documentation;
- the shape of `tool_response` — documented only as "an object"; the `content` keys here are assumed,
  and nothing Council does depends on them but the text a knowledge write's answer carries.

The session id and the paths are made up (`/work/cwd`).
