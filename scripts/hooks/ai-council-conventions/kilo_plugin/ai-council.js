// Council's plugin for Kilo Code (the opencode V1 plugin API Kilo carries): the hook program's events,
// handed over from inside Kilo.
//
// The installer copies this file to `<kilo config>/plugin/ai-council.js` — Kilo loads single files there
// by itself, not directories — and writes `ai-council.json` beside it: the program, the agent it names
// (`--agent`), the hooks each Kilo event runs and their time limit. For every registered hook the plugin
// sends the program one JSON payload on stdin and applies what the program printed: `parts` are appended
// to the person's message (`chat.message`), `system` to the system prompt of one model call. Hooks
// registered under `plugin.setup` run once, when Kilo loads the plugin; hooks registered under a bus
// event (`session.created`, `session.idle`) run when Kilo publishes it. What a hook does, and what its
// answer is, the program decides (council-hooks/src/adapters/kilo.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, the event is left as it was. Nor pass the event whole: the system
// prompt, the model, the message history and a session's record are left out. Nor hold the end of a
// turn: `session.idle` is published after the turn ended. Nor run as a V2 plugin (`{id, setup}`): Kilo
// loads only the V1 shape.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

function registration() {
  try {
    return JSON.parse(readFileSync(new URL("./ai-council.json", import.meta.url), "utf8"));
  } catch {
    return null;
  }
}

function payload(name, sessionId, directory, event) {
  return JSON.stringify({ hook_event_name: name, session_id: sessionId ?? "", cwd: directory, event });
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

function answerOf(text) {
  if (!text.trim()) return null;
  try {
    const answer = JSON.parse(text);
    return answer && typeof answer === "object" ? answer : null;
  } catch {
    return null;
  }
}

// A text part Kilo takes as one of the person's: the ids of the message it joins, an id of its own.
function partBeside(parts, text, index) {
  const first = parts[0] ?? {};
  return { ...first, id: `${first.id ?? "prt_aicouncil"}c${index}`, type: "text", text };
}

function apply(output, answer) {
  if (!answer || !output) return;
  if (Array.isArray(answer.parts) && Array.isArray(output.parts)) {
    for (const part of answer.parts) {
      if (typeof part?.text === "string") output.parts.push(partBeside(output.parts, part.text, output.parts.length));
    }
  }
  if (Array.isArray(answer.system) && Array.isArray(output.system)) {
    for (const text of answer.system) if (typeof text === "string") output.system.push(text);
  }
}

// The plugin's own moment, not a Kilo event: the hooks registered here run once, when Kilo loads the
// plugin. Not awaited — Kilo's start does not wait on Council.
const AT_LOAD = "plugin.setup";

// What of each hook's arguments the program reads; the rest (the model, the system prompt, metadata)
// stays in Kilo. A built-in tool's answer is `output.output`, an MCP tool's is `output.content`.
const SHAPES = {
  "chat.message": (input, output) => ({ ...input, messageID: output?.message?.id, parts: output?.parts ?? [] }),
  "experimental.chat.system.transform": (input) => ({ sessionID: input?.sessionID }),
  "tool.execute.before": (input, output) => ({ ...input, args: output?.args }),
  "tool.execute.after": (input, output) => ({ ...input, title: output?.title, output: output?.output ?? output?.content }),
};

export const AiCouncil = async (ctx) => {
  const reg = registration();
  if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return {};
  const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
  const directory = ctx?.directory ?? "";
  const call = (hook, body) => run(reg.program, ["--agent", reg.agent, hook], body, timeoutMs);
  for (const hook of reg.hooks[AT_LOAD] ?? []) call(hook, payload(AT_LOAD, "", directory, {}));
  const hooks = {};
  for (const [name, shape] of Object.entries(SHAPES)) {
    const registered = reg.hooks[name];
    if (!Array.isArray(registered)) continue;
    hooks[name] = async (input, output) => {
      const body = payload(name, input?.sessionID, directory, shape(input, output));
      for (const hook of registered) apply(output, answerOf(await call(hook, body)));
    };
  }
  hooks.event = async ({ event }) => {
    const registered = reg.hooks[event?.type];
    if (!Array.isArray(registered)) return;
    const properties = event.properties ?? {};
    const session = properties.sessionID ?? properties.info?.id ?? "";
    const where = properties.info?.directory ?? directory;
    const body = payload(event.type, session, where, { type: event.type, sessionID: session, directory: where });
    for (const hook of registered) await call(hook, body);
  };
  return hooks;
};
