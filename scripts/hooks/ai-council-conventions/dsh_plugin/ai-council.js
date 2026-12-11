// Council's plugin for DeepSeek Harness: the hook program's events, handed over from inside the agent.
//
// DeepSeek Harness composes Cordis plugins from patch layers; the installer writes `registration.json`
// beside a copy of this file and a row of its own in the home patch (`${DSH_HOME:-~/.dsh}/cordis.patch.yml`)
// whose `name` is this file's address, so every profile loads it with no package to install. For every
// event the registration names, the plugin sends the program one JSON payload on stdin — the event's
// name, the session, its directory and the event's own fields — and applies what the program printed:
// `context` (a message for the model: with the step on `agent/pre-step`, after the tool's answer on
// `tools/post-execute`), `deny` (a refusal of the call, its reason for the model) and `steer` (the turn
// goes on with the text). What a hook does, and what its answer is, the program decides
// (council-hooks/src/adapters/dsh.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, the event goes on as if no plugin were there, and nothing is thrown:
// a failure of Council's program must not stop the agent. Nor pass the event whole: the history, the
// system prompt and the tool's raw value are left out.

import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";

export const name = "ai-council-hooks";

// The session format refuses a message whose source is the retired `plugin` wrapper: a producer names
// its own kind.
const SOURCE = Object.freeze({ kind: "ai-council" });

function registration() {
  try {
    return JSON.parse(readFileSync(new URL("./registration.json", import.meta.url), "utf8"));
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
      child = spawn(program, args, { stdio: ["pipe", "pipe", "ignore"], windowsHide: true });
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

function parsed(text) {
  if (!text.trim()) return undefined;
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : undefined;
  } catch {
    return undefined;
  }
}

function texts(content) {
  if (!Array.isArray(content)) return "";
  return content
    .filter((block) => block && block.type === "text" && typeof block.text === "string")
    .map((block) => block.text)
    .join("");
}

function message(text) {
  return Object.freeze({ id: randomUUID(), role: "user", content: [{ type: "text", text }], source: SOURCE });
}

function said(answers, key) {
  return answers.map((answer) => answer[key]).filter((text) => typeof text === "string" && text);
}

export function apply(ctx) {
  const reg = registration();
  if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return;
  const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
  const hooks = (event) => (Array.isArray(reg.hooks[event]) ? reg.hooks[event] : []);

  // Every hook of the event, in the registration's order; the answers that parsed.
  async function ask(event, agent, fields) {
    const header = agent?.session?.header ?? {};
    const input = JSON.stringify({
      hook_event_name: event,
      session_id: header.id ?? "",
      cwd: header.cwd ?? "",
      event: fields,
    });
    const answers = [];
    for (const hook of hooks(event)) {
      const answer = parsed(await run(reg.program, ["--agent", reg.agent, hook], input, timeoutMs));
      if (answer) answers.push(answer);
    }
    return answers;
  }

  const on = (event, listener) => {
    if (hooks(event).length > 0) ctx.on(event, listener);
  };

  on("agent/created", ({ agent, source }) => ask("agent/created", agent, { source: source ?? "" }));

  on("agent/pre-step", async ({ agent, messages }, next) => {
    const entering = Array.isArray(messages) ? messages : [];
    const fields = {
      sources: entering.map((entry) => entry?.source?.kind ?? ""),
      prompt: entering.filter((entry) => entry?.source?.kind === "user").map((entry) => texts(entry.content)).join("\n"),
    };
    const context = said(await ask("agent/pre-step", agent, fields), "context");
    const downstream = await next();
    if (context.length === 0 || downstream?.kind !== "enter") return downstream;
    return { ...downstream, messages: [...downstream.messages, message(context.join("\n\n"))] };
  });

  on("tools/pre-execute", async (exec, next) => {
    const fields = { name: exec.name, arguments: exec.arguments ?? {}, callId: exec.callId ?? "" };
    const refusal = said(await ask("tools/pre-execute", exec.agent, fields), "deny");
    if (refusal.length > 0) return { kind: "deny", reason: refusal.join("\n\n") };
    return next();
  });

  on("tools/post-execute", async (exec, result, next) => {
    const fields = {
      name: exec.name,
      arguments: exec.arguments ?? {},
      callId: exec.callId ?? "",
      isError: Boolean(result?.isError),
      result: texts(result?.content),
    };
    const context = said(await ask("tools/post-execute", exec.agent, fields), "context");
    const downstream = await next();
    if (context.length === 0) return downstream;
    return { ...downstream, additionalContexts: [message(context.join("\n\n")), ...(downstream?.additionalContexts ?? [])] };
  });

  on("agent/turn-stopping", async ({ agent }) => {
    const steer = said(await ask("agent/turn-stopping", agent, {}), "steer");
    if (steer.length > 0) agent.steer(message(steer.join("\n\n")));
  });

  on("agent/disposed", ({ agent }) => ask("agent/disposed", agent, {}));
}
