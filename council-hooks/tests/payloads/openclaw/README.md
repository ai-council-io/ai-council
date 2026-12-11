# OpenClaw payloads

What Council's plugin for OpenClaw (`scripts/hooks/ai-council-conventions/openclaw_plugin/index.js`) handed
the hook program on stdin, recorded on 2026-12-03 (HK-7.35 part 12): OpenClaw 2026.12.1 (npm `openclaw`, Node
24.23.0) in a sandbox HOME, `openclaw agent --local` on a fake OpenAI-compatible provider, the plugin linked
with `openclaw plugins install --link <dir> --accept-capabilities` and its registration pointing at a
recording program.

- `setup`, `prompt`, `before-*` / `after-*` (`shell`, `read`, `write`), `finalize` — one turn that called
  `exec`, `read` and `write` (relative paths);
- `before-dispatch`, `before-mcp-write`, `after-mcp-write`, `after-dispatch`, `before-edit`, `after-edit`,
  `agent-end` — another turn that called an MCP server registered as `ai-council` in `mcp.servers` (a local
  stand-in answering like Council's `update_knowledge`) through `dispatch_action`, then `edit` on an
  absolute path. OpenClaw fires the tool hooks for `dispatch_action` and, inside it, for the server's tool
  by its own name (`ai-council__update_knowledge`), with `result.content` and `result.details.mcpServer`.

The agent's workspace is replaced by `/work`, the directory OpenClaw was started in by `/launch`, the sandbox
HOME by `/home` and the host name by `host`; nothing else was written by hand.
