// Council's plugin for Amp: the hook program's events, handed over from inside Amp's plugin runtime.
//
// The installer copies this file to `<amp config>/plugins/ai-council.js` — Amp loads single files there by
// itself — and writes `ai-council.json` beside it: the program, the agent it names (`--agent`), the hooks
// each Amp event runs and their time limit. For every registered hook the plugin sends the program one
// JSON payload on stdin and hands Amp what the program printed: on `agent.start` the messages of every
// hook joined into one (`{message: {content, display}}`), on the other events the first answer given
// (`agent.end`'s `{action: "continue", userMessage}`). Hooks registered under `plugin.setup` run once,
// when Amp loads the plugin. The call's shell command and the files it changes are read with Amp's own
// helpers (`amp.helpers`), so the program needs no knowledge of each tool's input. What a hook does, and
// what its answer is, the program decides (council-hooks/src/adapters/amp.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, Amp gets no answer from it. Nor see a tool that runs on Amp's servers
// (`Task`, `skill`, MCP servers connected in Amp's settings): Amp fires no event for those. Built from
// Amp's plugin types and documentation and run in Amp's plugin runtime; never seen in a turn (HK-D24).

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

function registration() {
  try {
    return JSON.parse(readFileSync(new URL("./ai-council.json", import.meta.url), "utf8"));
  } catch {
    return null;
  }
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

// What Amp's own helpers say a tool call does: its shell command and the files it changes.
function toolFacts(amp, event) {
  const facts = {};
  try {
    const shell = amp.helpers?.shellCommandFromToolCall?.(event);
    if (shell?.command) facts.shell = { command: shell.command, dir: shell.dir ?? null };
  } catch {}
  try {
    const files = amp.helpers?.filesModifiedByToolCall?.(event);
    if (Array.isArray(files)) facts.files = files.map((uri) => amp.helpers.filePathFromURI(uri));
  } catch {}
  return facts;
}

function directoryOf(amp) {
  const root = amp.system?.workspaceRoot;
  return root?.fsPath ?? process.cwd();
}

// The answers of an event's hooks, as one: messages added to the person's prompt join; on any other
// event the first answer stands.
function combine(answers) {
  const messages = answers.map((a) => a?.message?.content).filter((text) => typeof text === "string" && text);
  if (messages.length > 0) return { message: { content: messages.join("\n\n"), display: false } };
  return answers.find((a) => a && Object.keys(a).length > 0);
}

// The plugin's own moment, not an Amp event: the hooks registered here run once, when Amp loads the
// plugin. Not awaited — Amp's start does not wait on Council.
const AT_LOAD = "plugin.setup";
const TOOL_EVENTS = new Set(["tool.call", "tool.result"]);

export default function (amp) {
  const reg = registration();
  if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return;
  const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
  const call = (hook, body) => run(reg.program, ["--agent", reg.agent, hook], body, timeoutMs);
  const payload = (name, event) =>
    JSON.stringify({
      hook_event_name: name,
      session_id: event?.thread?.id ?? "",
      cwd: directoryOf(amp),
      event: TOOL_EVENTS.has(name) ? { ...event, ...toolFacts(amp, event) } : (event ?? {}),
    });
  for (const hook of reg.hooks[AT_LOAD] ?? []) call(hook, payload(AT_LOAD, {}));
  for (const [name, hooks] of Object.entries(reg.hooks)) {
    if (name === AT_LOAD || !Array.isArray(hooks)) continue;
    amp.on(name, async (event) => {
      const body = payload(name, event);
      const answers = [];
      for (const hook of hooks) answers.push(answerOf(await call(hook, body)));
      return combine(answers);
    });
  }
}
