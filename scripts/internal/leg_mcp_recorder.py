"""A recording proxy between an agent's MCP bridge and the stand: what each request said about its session.

``start(upstream, log)`` serves on a free local port, forwards every POST to ``upstream`` whole (headers
included) and writes one JSON line per request to ``log`` — its JSON-RPC method and the
``X-AI-Council-Session-ID``, ``X-AI-Council-Session-Source`` and ``X-AI-Council-Tree`` headers the
bridge stamped on it, the shape leg 16l's recorder (``mcp-attribution-leg.sh``) writes. A row is
written after the upstream answered or failed, so a refused request is recorded all the same.
``point(config, server, url)`` makes an installed MCP registration of the bridge in JSON send to the
proxy, ``point_toml(config, url)`` the one in a TOML ``config.toml`` (Codex, Grok) or a YAML
``config.yaml`` (Goose); each returns where it sent before. The bridge's variables are found under
whatever name the agent gives them (``env``, opencode's ``environment``, Goose's ``envs``), the
registration under a key or a path of keys (opencode's ``mcp.servers``). ``record_bridge(config, log)``
does both halves for an agent leg — starts the proxy to the address the registration names and points
the registration at it — and ``names_a_tree(log, recorded)`` is the verdict that a tool call the bridge
sent named the working tree (HK-7.43). ``unbridge(config)`` is the leg's break ``http-mcp``: Council's
entry back in the remote form the installer wrote before the agent went through the bridge.
``gate(upstream, log)`` is a proxy that holds every request unanswered until its ``opened`` event is
set, then records and forwards like ``start`` — a Council whose port accepts and never answers, which
comes back when the leg says so (HK-7.44); ``bridge_url(config)`` is where a registration sends.

What it does not do: judge anything, or stream — the upstream's answer is read whole and handed on, a refusal
with its status (a client reads a 400 to ``server/discover`` as "an older server", HK-7.43).
"""
from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SESSION_HEADER = "X-AI-Council-Session-ID"
SOURCE_HEADER = "X-AI-Council-Session-Source"
TREE_HEADER = "X-AI-Council-Tree"
#: The bridge's address in the entry Council's installer writes in TOML (``toml_server.rs``): one
#: inline ``env`` table holding ``AI_COUNCIL_MCP_URL = "<url>"``; in YAML (``yaml_server.rs``) one line
#: ``AI_COUNCIL_MCP_URL: "<url>"`` of the entry's variables.
_TOML_URL = re.compile(r'(AI_COUNCIL_MCP_URL = ")([^"]*)(")')
_YAML_URL = re.compile(r'(AI_COUNCIL_MCP_URL: ")([^"]*)(")')
_TEXT_URL = {".toml": _TOML_URL, ".yaml": _YAML_URL, ".yml": _YAML_URL}
#: A registration's key: one key, or the path of keys its servers live under.
Key = str | tuple[str, ...]
_HOP_BY_HOP = ("host", "content-length", "connection")


def _request_facts(raw: bytes) -> dict[str, str]:
    try:
        message = json.loads(raw) or {}
        facts = {"method": str(message.get("method", "?"))}
        if facts["method"] == "tools/call":
            params = message.get("params")
            meta = params.get("_meta") if isinstance(params, dict) else None
            thread = meta.get("threadId") if isinstance(meta, dict) else None
            if isinstance(thread, str) and thread:
                facts["thread"] = thread
        return facts
    except (ValueError, AttributeError):
        return {"method": "?"}


def _forward(upstream: str, raw: bytes, headers: dict[str, str]) -> tuple[bytes, str, int, str | None]:
    """The upstream's answer to one request: body, content type, status, MCP session id."""
    request = urllib.request.Request(upstream, data=raw, method="POST", headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:  # noqa: S310
            return (answer.read(), answer.headers.get("content-type", ""), answer.status,
                    answer.headers.get("mcp-session-id"))
    except urllib.error.HTTPError as refused:  # the stand's refusal goes on as it is: its status is a signal
        return (refused.read(), refused.headers.get("content-type", ""), refused.code,
                refused.headers.get("mcp-session-id"))
    except OSError as exc:
        body = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": str(exc)}})
        return body.encode(), "application/json", 200, None


def _record_and_forward(handler: BaseHTTPRequestHandler, upstream: str, log: Path, lock: threading.Lock) -> None:
    raw = handler.rfile.read(int(handler.headers.get("content-length") or 0))
    row = {**_request_facts(raw), "session": handler.headers.get(SESSION_HEADER) or "",
           "source": handler.headers.get(SOURCE_HEADER) or "", "tree": handler.headers.get(TREE_HEADER) or ""}
    headers = {k: v for k, v in handler.headers.items() if k.lower() not in _HOP_BY_HOP}
    body, kind, status, session = _forward(upstream, raw, headers)
    with lock, log.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")
    handler.send_response(status)
    handler.send_header("content-type", kind or "application/json")
    handler.send_header("content-length", str(len(body)))
    if session:
        handler.send_header("mcp-session-id", session)
    handler.end_headers()
    handler.wfile.write(body)


def _handler(upstream: str, log: Path) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()

    class Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the name http.server dispatches to
            _record_and_forward(self, upstream, log, lock)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base class's name
            return

    return Recorder


class GatedServer(ThreadingHTTPServer):
    """``gate``'s server: closed until ``opened`` is set. Its held requests end with the process."""

    daemon_threads = True

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.opened = threading.Event()


def _gated(upstream: str, log: Path) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()

    class Gated(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the name http.server dispatches to
            opened = self.server.opened if isinstance(self.server, GatedServer) else threading.Event()
            if not opened.is_set():
                # Silent: the request is read by nobody, and its connection is dropped once the gate
                # opens — the bridge has given up on it long before.
                opened.wait()
                self.close_connection = True
                return
            _record_and_forward(self, upstream, log, lock)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base class's name
            return

    return Gated


def gate(upstream: str, log: Path) -> GatedServer:
    """A proxy to ``upstream`` that answers nothing until ``server.opened.set()``; ``shutdown()`` stops it."""
    server = GatedServer(_gated(upstream, log))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start(upstream: str, log: Path) -> ThreadingHTTPServer:
    """A proxy to ``upstream`` on a free local port, serving in a daemon thread; ``shutdown()`` stops it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(upstream, log))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _servers(data: dict, key: Key) -> dict:
    for part in (key,) if isinstance(key, str) else key:
        data = data[part]
    return data


def _variables(entry: dict) -> dict:
    """The member of a bridge's entry holding its variables, whatever the agent names it."""
    return next(member for member in entry.values() if isinstance(member, dict) and "AI_COUNCIL_MCP_URL" in member)


def point(config: Path, server: str, url: str, *, key: Key = "mcpServers") -> str:
    """Make the bridge registered as ``server`` under ``key`` of ``config`` (VS Code's is ``servers``) send to
    ``url``; the address it sent to before, or "" when the file names no bridge address (nothing is changed
    then)."""
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
        env = _variables(_servers(data, key)[server])
        before = str(env["AI_COUNCIL_MCP_URL"])
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return ""
    env["AI_COUNCIL_MCP_URL"] = url
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return before


def point_toml(config: Path, url: str) -> str:
    """Make the bridge Council's installer registered in the TOML (or YAML) ``config`` send to ``url``; the
    address it sent to before, or "" when the file names no bridge address, or more than one (nothing is
    changed then)."""
    pattern = _TEXT_URL.get(config.suffix, _TOML_URL)
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return ""
    found = pattern.findall(text)
    if len(found) != 1:
        return ""
    config.write_text(pattern.sub(lambda m: f"{m.group(1)}{url}{m.group(3)}", text), encoding="utf-8")
    return found[0][1]


def rows(log: Path) -> list[dict]:
    """What the proxy wrote down, in order; none when it never ran."""
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


#: The three lines of the bridge's table in TOML (``toml_server.rs``), the key and the address in its ``env``.
_TOML_BRIDGE = re.compile(
    r'command = "[^"\n]*"\nargs = \["mcp-bridge"[^\n]*\]\nenv = \{ AI_COUNCIL_MCP_TOKEN = "([^"]*)", '
    r'AI_COUNCIL_MCP_URL = "([^"]*)" \}\n')


def _bridge_url(config: Path, key: Key) -> str:
    try:
        text = config.read_text(encoding="utf-8")
        if config.suffix in _TEXT_URL:
            found = _TEXT_URL[config.suffix].findall(text)
            return found[0][1] if len(found) == 1 else ""
        return str(_variables(_servers(json.loads(text), key)["ai-council"])["AI_COUNCIL_MCP_URL"])
    except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration):
        return ""


def bridge_url(config: Path, *, key: Key = "mcpServers") -> str:
    """The address the bridge registered in ``config`` sends to; "" when it names none."""
    return _bridge_url(config, key)


def record_bridge(config: Path, log: Path, *, key: Key = "mcpServers") -> ThreadingHTTPServer | None:
    """A recording proxy to the stand the bridge registered in ``config`` (JSON under ``key``, or TOML) sends
    to, the registration pointed at it; None when ``config`` names no bridge address — an entry in the
    remote form, or none."""
    upstream = _bridge_url(config, key)
    if not upstream:
        return None
    recorder = start(upstream, log)
    proxy = f"http://127.0.0.1:{recorder.server_address[1]}/mcp"
    textual = config.suffix in _TEXT_URL
    pointed = point_toml(config, proxy) if textual else point(config, "ai-council", proxy, key=key)
    if not pointed:
        recorder.shutdown()
        return None
    return recorder


def names_a_tree(log: Path, recorded: bool, agent: str, *, method: str = "tools/call") -> str:
    """``ok`` when a ``method`` request Council's bridge sent named a working tree — the bridge measures the
    folder the agent started it in — else why not. A tool call is judged by default: it is the request a
    write of knowledge rides on. An agent that takes no turn without an account is judged on the
    ``tools/list`` its own command sends: the bridge stamps the same place on every request."""
    if not recorded:
        return f"the install registered no address of Council's MCP bridge in {agent}'s settings"
    calls = [row for row in rows(log) if row.get("method") == method]
    if any(row.get("tree") for row in calls):
        return "ok"
    return f"no {method} of Council's bridge named a working tree: {calls[:3]!r}"


def sessions_named(home: Path, pattern: str) -> list[str]:
    """The agent's own names of the sessions it ran, read off its record under ``home``: the stem of
    each file ``pattern`` matches, the name of each directory it matches."""
    return sorted({path.stem if path.is_file() else path.name for path in home.glob(pattern)})


def carries_the_session(log: Path, recorded: bool, agent: str, sessions: list[str], *,
                        method: str = "tools/call") -> str:
    """``ok`` when a ``method`` request Council's bridge sent carried one of ``sessions`` — the agent's own
    names of its sessions — from the marker the ``session-marker`` hook wrote under the agent's process
    (source ``hook``); else why not. The tree is ``names_a_tree``'s to judge, so one broken link reddens
    one marker; an entry left in the remote form reddens both, as no bridge names either. Most agents'
    bridges connect before the session's start hooks run, so their opening requests carry no session by
    construction, and a tool call is judged; an agent that takes no turn without an account is judged on
    the request it sends once connected (Devin's ``prompts/list``, HK-7.43)."""
    if not recorded:
        return f"the install registered no address of Council's MCP bridge in {agent}'s settings"
    calls = [row for row in rows(log) if row.get("method") == method]
    if any(row.get("session") in sessions and row.get("source") == "hook" for row in calls):
        return "ok"
    return f"no {method} of Council's bridge named {agent}'s session {sessions} from the hook's marker: {calls[:3]!r}"


#: The bridge's block in YAML as ``yaml_server.rs`` writes it for Goose: the command, its arguments, then
#: its variables, the key first.
_YAML_BRIDGE = re.compile(
    r'(?m)^(\s+)cmd: "[^"\n]*"\n\s+args: \["mcp-bridge"[^\n]*\]\n\s+envs:\n'
    r'\s+AI_COUNCIL_MCP_URL: "([^"]*)"\n\s+AI_COUNCIL_MCP_TOKEN: "([^"]*)"\n')


def _yaml_remote(match: re.Match[str]) -> str:
    """Goose's remote extension lines in place of the bridge's: the address and the key's header."""
    indent, url, token = match.group(1), match.group(2), match.group(3)
    return f'{indent}uri: "{url}"\n{indent}headers:\n{indent}  Authorization: "Bearer {token}"\n'


def unbridge(config: Path, *, key: Key = "mcpServers", url_key: str = "httpUrl", remote: dict | None = None) -> None:
    """Council's bridge entry in ``config`` back in the remote form the installer wrote before (``url_key``
    and an ``Authorization`` header, with ``remote``'s fields over the entry's own — opencode's ``type``;
    ``url`` and ``headers`` in TOML; Goose's ``type: streamable_http``, ``uri`` and ``headers`` in YAML);
    nothing when there is none."""
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return
    if config.suffix == ".toml":
        config.write_text(_TOML_BRIDGE.sub(
            lambda m: f'url = "{m.group(2)}"\nheaders = {{ Authorization = "Bearer {m.group(1)}" }}\n', text),
            encoding="utf-8")
        return
    if config.suffix == ".yaml":
        text = _YAML_BRIDGE.sub(_yaml_remote, text).replace('type: "stdio"', 'type: "streamable_http"')
        config.write_text(text, encoding="utf-8")
        return
    try:
        data = json.loads(text)
        entry = _servers(data, key)["ai-council"]
        env = _variables(entry)
    except (ValueError, KeyError, TypeError, StopIteration):
        return
    for field in [name for name, member in entry.items() if member is env] + ["command", "args"]:
        entry.pop(field, None)
    entry.update(remote or {})
    entry[url_key] = env["AI_COUNCIL_MCP_URL"]
    entry["headers"] = {"Authorization": f"Bearer {env['AI_COUNCIL_MCP_TOKEN']}"}
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
