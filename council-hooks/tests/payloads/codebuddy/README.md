# CodeBuddy Code 2.188.1 — recorded hook payloads

Recorded 2026-12-02 (HK-7.35, part 5) by a hook that saved its stdin: the public npm build
`@tencent-ai/codebuddy-code@2.188.1` in a sandbox HOME, no sign-in, on a fake OpenAI-compatible
model given as a custom model (`~/.codebuddy/models.json`), `codebuddy -p -y --model smoke`,
one turn that called `Read`, `Bash`, `Write`, `Edit`, `ToolSearch` and Council's MCP tool through
`DeferExecuteTool`, its end held once by a second Stop hook (`hold.py`).

What was changed by hand, and nothing else:

- the sandbox's directories are replaced by `/work` (`/work/home` is HOME, `/work/cwd` the session's
  directory, `/work/probe` the probe's scripts), and the session record's project folder by `work-cwd`;
- Council's answer to `list_projects` is replaced by `PROJECTS-ANSWER`, in the shape CodeBuddy gave it
  (a list of content blocks for the MCP tool, a string for `DeferExecuteTool`).

`session-end.json` is missing on purpose: `codebuddy -p` ran no SessionEnd hook in three runs.
