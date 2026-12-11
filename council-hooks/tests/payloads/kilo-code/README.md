# Kilo Code payloads

What Council's plugin for Kilo Code (`scripts/hooks/ai-council-conventions/kilo_plugin/ai-council.js`) handed
the hook program on stdin, recorded on 2026-12-02 (HK-7.35 part 11): Kilo Code CLI 7.8.40 (npm
`@kilocode/cli-linux-x64`) in a sandbox HOME, on a fake OpenAI-compatible provider, the plugin installed as one
file in `~/.config/kilo/plugin` with its registration pointing at a recording program.

- `setup`, `session-created`, `prompt`, `system`, `idle`, `before-*` / `after-*` (`shell`, `write`, `edit`,
  `read`) — one turn that called `bash`, `write` (a relative path), `edit` (an absolute one) and `read`;
- `after-mcp-write` — another turn that called an MCP server registered as `ai-council` (a local stand-in
  answering like Council's `update_knowledge`): Kilo names the tool `ai-council_update_knowledge` and hands
  its answer as the MCP content list.

The session's directory is replaced by `/work` (and `work` in Kilo's titles, which drop the leading slash);
nothing else was written by hand.
