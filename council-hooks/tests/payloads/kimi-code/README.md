# Kimi Code CLI 2.8.1 — recorded hook payloads

Recorded 2026-12-02 (HK-7.35, part 8) by a hook that saved its stdin: the public npm build
`@moonshot-ai/kimi-code@2.8.1` in a sandbox HOME, no sign-in, on a fake OpenAI-compatible model given
as Kimi's own provider (`~/.kimi-code/config.toml`: `[providers.smoke] type = "openai"`), Council's MCP
server in `~/.kimi-code/mcp.json` (`{url, bearerTokenEnvVar}`), `kimi -p`, one turn that called
`Write`, `Read`, `Edit`, `Bash` and Council's `list_projects`. `after-refused.json` is from a second
run whose PreToolUse hook refused the `Bash` call.

What was changed by hand, and nothing else:

- the sandbox's directories are replaced by `/work` (`/work/home` is HOME, `/work/cwd` the session's
  directory);
- Council's answer to `list_projects` is replaced by `PROJECTS-ANSWER`, and the refusal's reason by
  `REFUSAL-REASON`.

`session-end.json` is missing on purpose: `kimi -p` ran no SessionEnd hook in three runs. Kimi
also raises events Council registers nothing on (`TurnStarted`, `UserPromptQueued`, `PreCompact`, …);
they are not kept here.
