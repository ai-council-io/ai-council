# Junie CLI 26.11.4 (4231.2, EAP) — recorded hook payloads

Recorded 2026-12-02 (HK-7.35, part 9) by a hook that saved its stdin, registered for every event in
`$JUNIE_HOME/config.json`: the public build `junie-eap-4231.2-linux-amd64.zip` from
github.com/JetBrains/junie/releases in a sandbox (`HOME` and `JUNIE_HOME` both set — Junie takes its
home from the system's user record, not from `HOME`), no JetBrains sign-in, on a fake LiteLLM proxy
(`junie --provider litellm --litellm-url … --model gpt-5.5 --task …`), a stand-in MCP server named
`ai-council` with one tool in `$JUNIE_HOME/mcp/mcp.json`. One turn: `create`, `search_replace`,
`multi_edit`, `enable_mcp` (Junie offers an MCP server's tools only after it), the MCP tool, `bash`,
`open`, `submit`. The release build 4231.3 hands the same payloads.

What was changed by hand, and nothing else:

- the sandbox's directories are replaced by `/work` (`/work/junie-home` is `JUNIE_HOME`,
  `/work/project` the session's project); `/tmp/junie-session-…` is Junie's own scratch directory and
  is left as it was;
- the stand-in MCP tool answers `PROJECTS-ANSWER`.

Worth knowing when reading them: `cwd` is `JUNIE_HOME`, not the project — the project is
`project_path`; the model's `create`, `search_replace` and `open` reach hooks as `Write`, `Edit` and
`Read`, while `multi_edit` keeps its own name; an MCP tool is `mcp_<server>_<tool>`. `enable_mcp` and
`submit` payloads are not kept: Council registers nothing on them.
