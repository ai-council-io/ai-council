"""The host side of a replay (`replay.py`): the tree B's writes stand in, the client's hooks around each event and the
client's MCP bridge the writes go through — each as the client in the VM had it, on this host, under a home and a run
directory of the replay's own (`ReplayHome`).

## The home and the places

`home` is what the stand's installer leaves in a developer's home: `install-hooks.sh` run with HOME pointed at it and
the copy's bench key, `config.json` naming the tree's directory as the copy and self-update off — as the B layer of the
VM has it (`knowledge/note/3354965f00bc4b0c8c00331a89b3ca21`). `.claude/settings.json` registers the hooks,
`.claude.json` the bridge. Every hook and the bridge run with an environment built from nothing but PATH, the locale,
HOME and the places the hooks keep outside HOME, each pointed into `run` (`PRIVATE_PLACES`, held against the hooks'
own sources by a test): the key, the session, the state and the log of whoever starts the replay do not reach them.

## Which hooks

`COUNCIL_HOOKS`: those that put something into Council or that the bridge reads — the session's marker
(`council-hooks session-marker`), the tree's branch (`council-hooks context`), the session's file events
(`council-hooks agent-telemetry`), the tree an entry was written over (`council-hooks knowledge-tree`) and the files a
write that names none rests on (`council-hooks knowledge-provenance`). A hook on the program is named by its
subcommand and run, as the installer registers it, as `command` + `args` without a shell (HK-D7). The rest change what
an agent is shown or let do, and a replay has no agent; `council-hooks reanalyze` is switched off in the measurement.

## The bridge's session

The bridge names the client's session by the marker `session-marker` writes for the client's pid, and reads it for
its own parent's — here, the replay. `session-marker` takes the nearest Claude Code client among its ancestors
first, so a replay started under a client would leave the marker under that client's pid and its writes under no
session: `BridgeCouncil.opened` refuses unless the marker for the replay's own pid names the session. Start the replay
outside any client (`systemd-run --user`).

## Waiting for what the hooks leave behind

A fire-and-forget hook hands its work to a process it leaves running: `knowledge-tree` reads `git status` in one,
`agent-telemetry` posts its events from one. Each run of the hooks carries a mark in its
environment, which those processes inherit. `HookRunner.run` waits for marked processes before the tree moves
or the next write asks for its window.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_council_shared.subprocess_reap import reaped

from ai_council_eval.dev_bench import own_tree
from ai_council_eval.dev_bench.replay import Point, ReplayStoppedError

#: The places the hooks keep outside HOME, and where in the run directory a replay keeps each.
PRIVATE_PLACES = {
    "AI_COUNCIL_STATE_ROOT": "state",
    "AI_COUNCIL_HOOK_LOG_FILE": "logs/hooks.log",
    "AI_COUNCIL_SESSION_MARKER_DIR": "mcp-sessions",
}
COUNCIL_HOOKS = ("council-hooks session-marker", "council-hooks context", "council-hooks agent-telemetry",
                 "council-hooks knowledge-tree", "council-hooks knowledge-provenance")
#: What the environment of a hook or of the bridge keeps from the replay's own: the commands and the locale.
_KEPT = re.compile(r"PATH|LANG|LANGUAGE|TZ|LC_[A-Z]+")
_RUN_MARK = "KC_BENCH_REPLAY_RUN"
#: How long the work a hook left behind may take; each of its requests is bounded at 8 s.
DETACHED_WAIT_S = 120.0
_POLL_S = 0.1
#: In `.git` of a tree a replay made: the only tree it stands at a commit, discarding what the files held.
REPLAY_MARK = "kc-bench-replay"
SERVER = "ai-council"
#: One write through the bridge.
CALL_TIMEOUT_S = 600.0
PROTOCOL_VERSION = "2025-06-18"
_LINE_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class ReplayHome:
    """The client's home (`home`) and the replay's own places (`run`)."""

    home: Path
    run: Path

    def place(self, name: str) -> Path:
        return self.run / PRIVATE_PLACES[name]

    def settings_env(self) -> dict[str, str]:
        """The `env` of `.claude/settings.json`, which the client gives every hook and server it starts — the
        installer puts the copy's key and Council's address there, not in the hooks' own config."""
        try:
            settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {str(name): str(value) for name, value in (settings.get("env") or {}).items()}

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        """What a hook or the bridge is started with: what the client gives them, nothing of whoever starts the
        replay. The replay is their client, and says so as Claude Code does to its children: `CLAUDE_PID` is its
        own pid, which `session-marker` takes when no client is among its ancestors and the bridge finds as
        its parent."""
        kept = {name: value for name, value in os.environ.items() if _KEPT.fullmatch(name)}
        places = {name: str(self.place(name)) for name in PRIVATE_PLACES}
        client = {"HOME": str(self.home), "CLAUDE_PID": str(os.getpid())}
        return kept | client | self.settings_env() | places | (extra or {})


async def _git(cwd: Path, *args: str, stdin: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(cwd), *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=None if env is None else {**os.environ, **env})
    async with reaped(proc):
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=own_tree.GIT_TIMEOUT_S)
    if proc.returncode:
        said = err.decode(errors="replace").strip()[-500:]
        msg = f"git {' '.join(args[:3])} in {cwd} failed ({proc.returncode}): {said}"
        raise ReplayStoppedError(msg)
    return out


@dataclass(frozen=True)
class GitTree:
    """The tree the writes stand in: a clone of the replay's own, on `main` as B's was, at a result with the next
    task's work laid over it uncommitted."""

    path: Path

    @classmethod
    async def at(cls, source: Path, path: Path) -> GitTree:
        """The replay's clone of `source` at `path`: made where nothing stands, taken where a replay made it."""
        if not path.exists():
            await _git(path.parent, "clone", "--quiet", str(source), str(path))
            (path / ".git" / REPLAY_MARK).write_text(f"{source}\n", encoding="utf-8")
        elif not (path / ".git" / REPLAY_MARK).is_file():
            msg = (f"{path} is not a tree a replay made: standing it at a commit would discard whatever work it holds; "
                   "name a path where nothing stands")
            raise ReplayStoppedError(msg)
        return cls(path)

    async def stand(self, at: Point, work: Point | None) -> None:
        for point in (at, work):
            if point is not None and point.bundle is not None:
                await own_tree.take_bundle(self.path, point.bundle, point.commit)
        await _git(self.path, "reset", "--quiet", "--hard")
        await _git(self.path, "clean", "--quiet", "-d", "--force")
        await _git(self.path, "checkout", "--quiet", "-B", "main", at.commit)
        if work is not None:
            await self._lay(at.commit, work.commit)

    async def _lay(self, at: str, work: str) -> None:
        """`work`'s files over `at` as the agent left them — changed, new and gone, none of it staged — and refused
        unless what stands is exactly `work`'s tree."""
        patch = await _git(self.path, "diff", "--binary", "--no-renames", "--full-index", at, work)
        if patch:
            await _git(self.path, "apply", "--whitespace=nowarn", "-", stdin=patch)
        stands = await self._files_tree()
        wanted = (await _git(self.path, "rev-parse", f"{work}^{{tree}}")).decode().strip()
        if stands != wanted:
            msg = f"{self.path} holds the tree {stands} once {work}'s work was laid over {at}, not {wanted}"
            raise ReplayStoppedError(msg)

    async def _files_tree(self) -> str:
        """The tree git would commit from the files as they stand — read through a copy of the index, so the
        index itself stays at the commit."""
        index = self.path / (await _git(self.path, "rev-parse", "--git-path", "index")).decode().strip()
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / "index"
            shutil.copyfile(index, copy)
            await _git(self.path, "add", "--all", env={"GIT_INDEX_FILE": str(copy)})
            return (await _git(self.path, "write-tree", env={"GIT_INDEX_FILE": str(copy)})).decode().strip()


@dataclass(frozen=True)
class Hook:
    name: str
    command: str
    timeout_s: float
    #: A hook on the program: what follows the command (`--agent <id> <subcommand>`), run without a shell.
    args: tuple[str, ...] = ()


def _hook_name(command: str, args: list[str]) -> str:
    """A script by its file; a hook on the program by its file and subcommand (`council-hooks knowledge-tree`)."""
    words = shlex.split(command) + args if command.strip() else []
    if not words:
        return ""
    rest = words[1:]
    if rest[:1] == ["--agent"]:
        rest = rest[2:]
    name = Path(words[0]).name
    return f"{name} {rest[0]}" if name == "council-hooks" and rest else name


def _matches(matcher: str, subject: str) -> bool:
    """The client's rule: no matcher, or `*`, matches every subject; otherwise the whole subject matches the
    matcher as a regular expression."""
    if matcher in ("", "*"):
        return True
    try:
        return re.fullmatch(matcher, subject) is not None
    except re.error:
        return matcher == subject


def _carrying(needle: bytes) -> list[int]:
    """The processes of this user whose environment holds `needle` (`NAME=value`)."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in environ.split(b"\0"):
            found.append(int(entry.name))
    return found


async def _left_behind_done(mark: str, wait_s: float = DETACHED_WAIT_S) -> None:
    needle, deadline = f"{_RUN_MARK}={mark}".encode(), time.monotonic() + wait_s
    # An exec between open and read can leave /proc/<pid>/environ empty for one scan.
    while left := _carrying(needle) or _carrying(needle):
        if time.monotonic() > deadline:
            msg = f"processes {left} the hooks left behind still run after {wait_s:g} s"
            raise ReplayStoppedError(msg)
        await asyncio.sleep(_POLL_S)


@dataclass(frozen=True)
class HookRunner:
    """The client's hooks for an event, as `settings.json` in the replay's home registers them — `COUNCIL_HOOKS`
    only — run in the tree with the event's payload on stdin, one after another."""

    home: ReplayHome
    tree: Path

    def hooks(self, event: str, subject: str) -> list[Hook]:
        settings = json.loads((self.home.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        found = []
        for group in (settings.get("hooks") or {}).get(event) or []:
            if not _matches(str(group.get("matcher") or ""), subject):
                continue
            for hook in group.get("hooks") or []:
                command = str(hook.get("command") or "")
                args = [str(arg) for arg in hook.get("args") or []]
                name = _hook_name(command, args)
                if hook.get("type") == "command" and name in COUNCIL_HOOKS:
                    found.append(Hook(name, command, float(hook.get("timeout") or 60), tuple(args)))
        return found

    def _env(self, mark: str, payload: dict[str, Any]) -> dict[str, str]:
        """The client's environment for a hook: the project directory, and the session as the payload names it."""
        session = {"CLAUDE_CODE_SESSION_ID": str(payload["session_id"])} if payload.get("session_id") else {}
        return self.home.env({_RUN_MARK: mark, "CLAUDE_PROJECT_DIR": str(self.tree), **session})

    async def run(self, event: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Return hook failures after waiting for marked processes. A child invisible to two consecutive
        scans of /proc can still be running when this returns."""
        subject = str(payload.get("tool_name", payload.get("source", "")))
        hooks = self.hooks(event, subject)
        if not hooks:
            return []
        mark = uuid.uuid4().hex
        env = self._env(mark, payload)
        body = json.dumps(payload | {"hook_event_name": event}).encode()
        failed = [said for hook in hooks if (said := await self._one(hook, body, env))]
        await _left_behind_done(mark)
        return [said | {"event": event, "subject": subject} for said in failed]

    async def _one(self, hook: Hook, body: bytes, env: dict[str, str]) -> dict[str, Any] | None:
        argv = (hook.command, *hook.args) if hook.args else ("/bin/sh", "-c", hook.command)
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=self.tree, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        async with reaped(proc):
            try:
                _, err = await asyncio.wait_for(proc.communicate(body), timeout=hook.timeout_s)
            except TimeoutError:
                return {"hook": hook.name, "exit": None, "said": f"still running after {hook.timeout_s:g} s"}
        if proc.returncode:
            return {"hook": hook.name, "exit": proc.returncode, "said": err.decode(errors="replace").strip()[-500:]}
        return None


@dataclass(frozen=True)
class HooksReach:
    """Where the hooks place the tree, and what the gateway answers them for that project with their own key."""

    project: str
    status: str


#: The hooks' own library places the tree and loads the key and the address, as each hook does before it writes;
#: then one request as theirs go — the header on stdin, never on an argv every user of the host can read.
async def hooks_reach(home: ReplayHome, tree: Path) -> HooksReach:
    """Where the hooks of `home` file what they see in `tree`, and whether the gateway takes their key there:
    the hook program's own answer (`council-hooks project-of`), with the client's environment."""
    program = home.home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    proc = await asyncio.create_subprocess_exec(
        str(program), "project-of", str(tree), cwd=tree, env=home.env(),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    async with reaped(proc):
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
    project, _, status = out.decode().strip().partition(" ")
    return HooksReach("" if project in ("", "-") else project, status or "000")


async def next_second() -> None:
    """Until the clock is a second past the one it is in: a file event stamped after this cannot fall in the window
    a write has just closed — `knowledge-provenance.sh` counts in whole seconds and leaves the closing one out."""
    await asyncio.sleep(1.0 - time.time() % 1.0 + 0.01)


def _registered(home: ReplayHome) -> dict[str, Any]:
    config = json.loads((home.home / ".claude.json").read_text(encoding="utf-8"))
    server = (config.get("mcpServers") or {}).get(SERVER)
    if not isinstance(server, dict):
        msg = f"{home.home}/.claude.json registers no MCP server {SERVER!r}"
        raise ReplayStoppedError(msg)
    if server.get("type", "stdio") != "stdio" or not server.get("command"):
        msg = (f"{home.home}/.claude.json registers {SERVER!r} over {server.get('type')!r}, not through the stdio "
               "bridge B's client had; a replay goes the way B's writes went")
        raise ReplayStoppedError(msg)
    return server


def _marked(home: ReplayHome, session: str) -> None:
    marker = home.place("AI_COUNCIL_SESSION_MARKER_DIR") / str(os.getpid())
    try:
        named = marker.read_text(encoding="utf-8").splitlines()[:1]
    except OSError:
        named = []
    if named != [session]:
        msg = (f"the session marker for the replay's pid {os.getpid()} names {named or 'nothing'}, not {session}: "
               "the session-marker hook marks the nearest Claude Code client among its ancestors, and the bridge "
               "would file "
               "the writes under no session — start the replay outside any client (systemd-run --user)")
        raise ReplayStoppedError(msg)


def _answer_text(result: dict[str, Any]) -> str:
    return "".join(str(b.get("text", "")) for b in result.get("content") or [] if isinstance(b, dict))


class BridgeCouncil:
    """The client's MCP connection: the stdio bridge `.claude.json` registers, started in the tree with the
    registration's environment, spoken to as a client speaks to it — `initialize`, then `tools/call`."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stdin is None or proc.stdout is None:
            msg = "the bridge was started without its pipes"
            raise ReplayStoppedError(msg)
        self._proc, self._in, self._out = proc, proc.stdin, proc.stdout
        self._next = 0

    @classmethod
    @contextlib.asynccontextmanager
    async def opened(cls, home: ReplayHome, tree: Path, session: str) -> AsyncIterator[BridgeCouncil]:
        server = _registered(home)
        _marked(home, session)
        log = home.run / "logs" / "bridge.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as err:
            proc = await asyncio.create_subprocess_exec(
                str(server["command"]), *(str(arg) for arg in server.get("args") or []), cwd=tree,
                env=home.env({str(k): str(v) for k, v in (server.get("env") or {}).items()}),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=err, limit=_LINE_LIMIT)
            async with reaped(proc):
                council = cls(proc)
                await council._request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                                      "clientInfo": {"name": "kc-bench-replay", "version": "1"}})
                await council._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                try:
                    yield council
                finally:
                    await council._close()

    async def call(self, tool: str, arguments: dict[str, Any]) -> str:
        """Council's answer as the client hands it to the hooks: the structured result, else the text."""
        result = await self._request("tools/call", {"name": tool, "arguments": arguments})
        if result.get("isError"):
            msg = f"Council refused {tool}: {_answer_text(result)[:1_000]}"
            raise ReplayStoppedError(msg)
        if isinstance(result.get("structuredContent"), dict):
            return json.dumps(result["structuredContent"], ensure_ascii=False, separators=(",", ":"))
        return _answer_text(result)

    async def _send(self, message: dict[str, Any]) -> None:
        self._in.write(json.dumps(message).encode() + b"\n")
        await self._in.drain()

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next += 1
        await self._send({"jsonrpc": "2.0", "id": self._next, "method": method, "params": params})
        while True:
            message = await self._receive()
            if "method" in message:  # the server asks the client something; the replay offered no capability
                if "id" in message:
                    await self._send({"jsonrpc": "2.0", "id": message["id"],
                                      "error": {"code": -32601, "message": "not offered by the replay"}})
                continue
            if message.get("id") == self._next:
                break
        if "error" in message:
            msg = f"the bridge answered {method} with an error: {message['error']}"
            raise ReplayStoppedError(msg)
        return message.get("result") or {}

    async def _receive(self) -> dict[str, Any]:
        line = await asyncio.wait_for(self._out.readline(), timeout=CALL_TIMEOUT_S)
        if not line:
            msg = f"the bridge ended (exit {self._proc.returncode}); its own words are in its log"
            raise ReplayStoppedError(msg)
        return json.loads(line)

    async def _close(self) -> None:
        self._in.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._proc.wait(), timeout=10)
