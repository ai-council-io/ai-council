// Council's server plugin for opencode V2: the hook program's events, handed over from inside opencode.
//
// The installer copies this file to `<opencode config>/plugins/ai-council/index.js`, which opencode loads
// by itself, and writes `registration.json` beside it: the program, the agent it names (`--agent`), the
// hooks each opencode hook runs and their time limit. For every registered hook the plugin sends the
// program one JSON payload on stdin and applies what the program printed to opencode's mutable event:
// an array is appended to the event's array (text into `system`), any other field is assigned (`effect`
// and `message` on a permission). Hooks registered under `plugin.setup` run once, when opencode loads
// the plugin. What a hook does, and what its answer is, the program decides
// (council-hooks/src/adapters/opencode.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, the event is left as it was. Nor pass the event whole: the transcript
// (`messages`), the system parts and the tool catalogue are left out. Nor run under opencode V1, whose
// plugins are functions returning hooks: this object has V2's `id` and `setup` only.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

const LEFT_OUT = new Set(["messages", "system", "tools", "options"]);

function registration() {
  try {
    return JSON.parse(readFileSync(new URL("./registration.json", import.meta.url), "utf8"));
  } catch {
    return null;
  }
}

function payload(name, event, directory) {
  const fields = {};
  for (const [key, value] of Object.entries(event ?? {})) {
    if (!LEFT_OUT.has(key)) fields[key] = value;
  }
  return JSON.stringify({ hook_event_name: name, session_id: event?.sessionID ?? "", cwd: directory, event: fields });
}

function run(program, args, input, timeoutMs) {
  return new Promise((resolve) => {
    let out = "";
    let settled = false;
    const finish = (value) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        resolve(value);
      }
    };
    let child;
    try {
      child = spawn(program, args, { stdio: ["pipe", "pipe", "ignore"] });
    } catch {
      resolve("");
      return;
    }
    const timer = setTimeout(() => {
      child.kill("SIGTERM");
      finish("");
    }, timeoutMs);
    child.on("error", () => finish(""));
    child.stdout.on("data", (chunk) => {
      out += chunk;
    });
    child.on("close", (code) => finish(code === 0 ? out : ""));
    child.stdin.on("error", () => {});
    child.stdin.end(input);
  });
}

function apply(event, text) {
  if (!text.trim()) return;
  let answer;
  try {
    answer = JSON.parse(text);
  } catch {
    return;
  }
  if (!answer || typeof answer !== "object") return;
  for (const [key, value] of Object.entries(answer)) {
    if (Array.isArray(value) && Array.isArray(event[key])) event[key].push(...value);
    else event[key] = value;
  }
}

const HOOK_DOMAINS = { session: "session", permission: "permission", tool: "tool" };

// The plugin's own moment, not an opencode hook: opencode V2 has no session start, so the hooks
// registered here run once, when opencode loads the plugin. Not awaited — opencode's start does not
// wait on Council, and each of these hooks hands its work to a detached copy and leaves.
const AT_LOAD = "plugin.setup";

function runAtLoad(reg, timeoutMs, directory) {
  const hooks = reg.hooks[AT_LOAD];
  if (!Array.isArray(hooks)) return;
  for (const hook of hooks) {
    run(reg.program, ["--agent", reg.agent, hook], payload(AT_LOAD, {}, directory), timeoutMs);
  }
}

export default {
  id: "ai-council",
  async setup(ctx) {
    const reg = registration();
    if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return;
    const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
    const directory = ctx.location?.directory ?? "";
    runAtLoad(reg, timeoutMs, directory);
    for (const [name, hooks] of Object.entries(reg.hooks)) {
      const dot = name.indexOf(".");
      const domain = HOOK_DOMAINS[name.slice(0, dot)];
      if (!domain || !ctx[domain]?.hook) continue;
      await ctx[domain].hook(name.slice(dot + 1), async (event) => {
        for (const hook of hooks) {
          apply(event, await run(reg.program, ["--agent", reg.agent, hook], payload(name, event, directory), timeoutMs));
        }
      });
    }
  },
};
