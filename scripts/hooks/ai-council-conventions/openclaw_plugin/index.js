// Council's plugin for OpenClaw: the hook program's events, handed over from inside OpenClaw.
//
// The installer copies this directory to `<OpenClaw state>/ai-council/` and writes `registration.json`
// beside it: the program, the agent it names (`--agent`), the hooks each OpenClaw hook runs and their
// time limit. OpenClaw loads the plugin only after the person consents once
// (`openclaw plugins install --link <that directory> --accept-capabilities`); the installer says so and
// does not consent for them. For every registered hook the plugin sends the program one JSON payload on
// stdin and hands OpenClaw what the program printed: on `before_prompt_build` every hook's
// `prependContext` joined into one, on `before_agent_finalize` every `revise` reason joined into one,
// on the other hooks nothing. Hooks registered under `plugin.setup` run once, when OpenClaw loads the
// plugin. OpenClaw gives its tool hooks no workspace, so the plugin keeps the one its turn hooks name,
// by session. What a hook does, and what its answer is, the program decides
// (council-hooks/src/adapters/openclaw.rs).
//
// What it does not do: decide anything for Council. When the program is missing, fails, prints what is
// not JSON or runs past its limit, OpenClaw gets no answer from it.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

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

const said = (text) => typeof text === "string" && text.length > 0;

// The answers of one OpenClaw hook's Council hooks, as one: text before the prompt joins, revise
// reasons join; anything else is not an answer OpenClaw is handed.
function combine(answers) {
  const context = answers.map((a) => a?.prependContext).filter(said);
  if (context.length > 0) return { prependContext: context.join("\n\n") };
  const reasons = answers.filter((a) => a?.action === "revise").map((a) => a.reason).filter(said);
  if (reasons.length > 0) return { action: "revise", reason: reasons.join("\n\n") };
  return undefined;
}

// The plugin's own moment, not an OpenClaw hook: the hooks registered here run once, when OpenClaw
// loads the plugin. Not awaited — OpenClaw's start does not wait on Council.
const AT_LOAD = "plugin.setup";

export default {
  id: "ai-council",
  name: "AI Council",
  description: "Hands OpenClaw's turn and tool events to the AI Council hook program.",
  register(api) {
    const reg = registration();
    if (!reg || typeof reg.program !== "string" || typeof reg.agent !== "string" || !reg.hooks) return;
    const timeoutMs = Math.max(1, Number(reg.timeout_s) || 5) * 1000;
    const workspaces = new Map();
    const directoryOf = (ctx) => {
      if (said(ctx?.workspaceDir)) {
        if (said(ctx.sessionKey)) workspaces.set(ctx.sessionKey, ctx.workspaceDir);
        return ctx.workspaceDir;
      }
      return workspaces.get(ctx?.sessionKey) ?? process.cwd();
    };
    const call = (hook, body) => run(reg.program, ["--agent", reg.agent, hook], body, timeoutMs);
    const payload = (name, event, ctx) =>
      JSON.stringify({
        hook_event_name: name,
        session_id: ctx?.sessionId ?? ctx?.sessionKey ?? "",
        cwd: directoryOf(ctx),
        event: event ?? {},
      });
    for (const hook of reg.hooks[AT_LOAD] ?? []) call(hook, payload(AT_LOAD, {}, {}));
    // The workspace of a session, kept before its first tool call whichever hooks are registered.
    api.on("agent_turn_prepare", (_event, ctx) => {
      directoryOf(ctx);
    });
    for (const [name, hooks] of Object.entries(reg.hooks)) {
      if (name === AT_LOAD || !Array.isArray(hooks) || hooks.length === 0) continue;
      api.on(
        name,
        async (event, ctx) => {
          const body = payload(name, event, ctx);
          const answers = [];
          for (const hook of hooks) answers.push(answerOf(await call(hook, body)));
          return combine(answers);
        },
        { timeoutMs: hooks.length * timeoutMs + 1000 },
      );
    }
  },
};
