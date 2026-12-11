// Council's extension for pi and oh-my-pi: the hook program's events, handed over from inside the agent.
//
// The installer copies this file to `<agent dir>/extensions/ai-council/index.js` and writes
// `registration.json` beside it: the program, the agent it names (`--agent`), the hooks each event runs
// and their time limit. For every registered event the extension sends the program one JSON payload on
// stdin and gives the agent back what the program printed, parsed, as the handler's answer. What a hook
// does, and what its answer is, the program decides (council-hooks/src/adapters/pi.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, the handler answers nothing and never throws: oh-my-pi blocks a tool
// call whose handler throws or times out, and a failure of Council's program must not stop the agent.
// Nor pass the event whole: the system prompt, messages and context are left out, the fields a hook
// reads are passed under the agent's own names.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

const EVENT_FIELDS = ["type", "reason", "prompt", "toolName", "toolCallId", "input", "content", "isError", "turn_id"];

function registration() {
  try {
    return JSON.parse(readFileSync(new URL("./registration.json", import.meta.url), "utf8"));
  } catch {
    return null;
  }
}

function payload(name, event, ctx) {
  const fields = {};
  for (const key of EVENT_FIELDS) {
    if (event && event[key] !== undefined) fields[key] = event[key];
  }
  let sessionId = "";
  try {
    sessionId = ctx?.sessionManager?.getSessionId?.() ?? "";
  } catch {
    sessionId = "";
  }
  return JSON.stringify({ hook_event_name: name, session_id: sessionId, cwd: ctx?.cwd ?? "", event: fields });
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

function answer(text) {
  if (!text.trim()) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

// pi takes one answer per handler, and several hooks of one event may speak (update-notice and
// doc-reminder on before_agent_start): their messages' texts are joined, so no hook's text is dropped.
function joined(earlier, later) {
  if (later === undefined) return earlier;
  const before = earlier?.message?.content;
  const after = later?.message?.content;
  if (typeof before !== "string" || typeof after !== "string") return later;
  return { ...later, message: { ...later.message, content: `${before}\n\n${after}` } };
}

export default function (pi) {
  const reg = registration();
  if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return;
  const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
  for (const [name, hooks] of Object.entries(reg.hooks)) {
    pi.on(name, async (event, ctx) => {
      let result;
      for (const hook of hooks) {
        const text = await run(reg.program, ["--agent", reg.agent, hook], payload(name, event, ctx), timeoutMs);
        result = joined(result, answer(text));
      }
      return result;
    });
  }
}
