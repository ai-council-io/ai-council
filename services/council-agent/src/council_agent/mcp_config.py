"""Startup reconciliation of the agent-owned configs (MCP + convention hooks).

``Settings.mcp_config_path`` is documented as "the MCP config file THIS agent
wrote for its vendor CLI" — the agent OWNS it. Until now nothing enforced that
ownership: only the provisioning scripts (``install-council-agent.sh`` /
``start-council-agent.sh``) ever wrote the file, which made it *install-time*
state rather than derived state.

That seam is a silent, permanent breakage:

* mcp-server forwards the caller's ``Authorization`` header to api-gateway and
  refuses an unauthenticated call. A VM enrolled BEFORE that requirement landed
  keeps a credential-less ``ai-council`` entry forever — every workspace turn
  loses the knowledge base (observed 2026-07-27: the mentor reported "Knowledge
  base unreachable … the MCP request carried no Authorization header" and the
  worker fell back to `grep`), and nothing re-runs the installer.
* Rotating the VM-agent JWT has the same failure mode.

The credential is something the agent knows authoritatively — systemd hands it
``jwt_token`` on every boot — so it is reconciled here on startup. The *URL* is
NOT: a deployment behind an ingress pins it once (``COUNCIL_MCP_URL``), so an
existing URL is preserved and one is only synthesised when the entry is absent.
Other servers in the file (playwright) are left untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import structlog

from council_agent.hooks_package import owned_elsewhere
from council_agent.workspace_egress import host_of, is_loopback_host

logger = structlog.get_logger(__name__)

#: The Council-side MCP endpoint port. Fixed across deployments; a non-standard
#: endpoint is expressed by pinning the whole URL at provisioning time instead.
MCP_PORT = 8090

#: The ``mcpServers`` key this project's Council endpoint lives under. Public
#: because the dispatcher reads the same entry out of the container copy to know
#: which URL the worker will actually dial.
SERVER_KEY = "ai-council"
_AUTHORIZATION = "Authorization"
_SERVER_KEY = SERVER_KEY
_FILE_MODE = 0o640
#: The convention hooks' config.json holds the same JWT and the installer
#: creates it 0600; reconciliation keeps it there.
_HOOKS_FILE_MODE = 0o600

#: The headers a task's MCP config names its caller with (ADR-098). Literals, because this agent
#: does not depend on ``ai-council-shared`` (T3.5.a); a test holds them to
#: ``ai_council_shared.mcp_config``.
SESSION_ID_HEADER = "X-AI-Council-Session-ID"
SESSION_SOURCE_HEADER = "X-AI-Council-Session-Source"
#: The task names its own run; it has no session bridge, and a refusal must not advise one.
SESSION_SOURCE_SPAWNER = "spawner"
TREE_HEADER = "X-AI-Council-Tree"
#: The kind of run this config starts (``ai_council_shared.mcp_config.RUN_KIND_HEADER``): a
#: workspace task. Without it MCP Live counts a task's calls with nobody's, and cannot show the
#: people apart from the background jobs.
RUN_KIND_HEADER = "X-AI-Council-Run-Kind"
RUN_KIND_TASK = "task"
_TREE_ID_HEX_DIGITS = 16


def tree_id(toplevel: str) -> str:
    """Council's name for the working tree whose top level is ``toplevel``, or "" for none.

    What it does not do: resolve anything. It hashes the path it is GIVEN — cleaned the way
    docker cleans a mount destination, and nothing more. The caller passes the path a stand has
    INSIDE its task container, where the convention hook runs ``git rev-parse --show-toplevel``;
    the stand is mounted there at its host spelling (path parity), and a host symlink above it
    does not exist inside. Resolving on the host would hash a path the hook never prints, and
    every reading this tree reports would then be invisible to the calls that name it.

    The identity is the hook's ``hook_tree_id`` and the MCP bridge's ``tree_id``: sha256 of the
    top-level path, first 16 hex digits. A gate executes the hook's code against this one.
    """
    if not toplevel:
        return ""
    return hashlib.sha256(os.path.normpath(toplevel).encode()).hexdigest()[:_TREE_ID_HEX_DIGITS]


def task_mcp_config(source_text: str, *, task_id: str, worktree: str, token: str) -> str:
    """The MCP config a task's claude loads: this agent's own, as that task and as its owner.

    The ``ai-council`` entry is the only one changed. It names the task as its session and the
    stand as its tree: the task id is the run the worker's hooks report under
    (``AI_COUNCIL_SPAWNER_SESSION_ID`` in the stand's settings), so a knowledge write finds the
    branch its own tree reported instead of guessing among every task of the project, and the
    tree turns a task that has reported nothing yet into an honest refusal rather than another
    task's branch. And it carries ``token`` — the task owner's, from Council (RN-3.1) — as its
    ``Authorization``, never the machine's credential the source holds: an empty ``token`` (no
    owner vouched for yet) leaves the entry with no credential at all.

    What it does not do: rewrite addresses — a copy for a task CONTAINER passes the source
    through ``rewrite_localhost`` and ``with_the_image_browser`` first. Nor name a server it does not own: only an HTTP
    ``ai-council`` entry carries headers, and the other servers (playwright) are left exactly as
    the source has them.

    Raises ``ValueError`` when the source is not a JSON object: a config the vendor CLI cannot
    load is not made loadable by adding headers to it.
    """
    doc = json.loads(source_text)
    if not isinstance(doc, dict):
        msg = "the agent's MCP config is not a JSON object"
        raise ValueError(msg)  # noqa: TRY004 — a malformed document, not a wrong argument type
    servers = doc.get("mcpServers")
    entry = servers.get(SERVER_KEY) if isinstance(servers, dict) else None
    if isinstance(entry, dict) and isinstance(entry.get("url"), str):
        headers = entry.get("headers")
        headers = dict(headers) if isinstance(headers, dict) else {}
        headers[SESSION_ID_HEADER] = task_id
        headers[SESSION_SOURCE_HEADER] = SESSION_SOURCE_SPAWNER
        headers[RUN_KIND_HEADER] = RUN_KIND_TASK
        tree = tree_id(worktree)
        if tree:
            headers[TREE_HEADER] = tree
        headers.pop(_AUTHORIZATION, None)
        if token:
            headers[_AUTHORIZATION] = f"Bearer {token}"
        entry["headers"] = headers
    return json.dumps(doc, indent=2) + "\n"


def conventions_hooks_dir() -> Path:
    """Where the agent keeps the convention-hook package (``council_agent.hooks_package``).

    One definition because four paths need the SAME directory: the keeper of the
    package, startup reconciliation of its ``config.json``, the per-task
    ``.claude/settings.json`` writer that points hook commands at it, and the container
    setup that reads the Council REST base the hooks will call from inside the stand.
    """
    return Path.home() / ".claude" / "hooks" / "ai-council-conventions"


def default_mcp_url(council_host: str) -> str:
    """Derive the MCP endpoint from the agent's Council address.

    ``council_host`` is the ``<host>:<grpc-port>`` the agent reverse-connects to.

    A REMOTE Council is addressed at its ORIGIN (``http://<host>/mcp``, proxied
    to mcp-server by ui nginx), not at mcp-server's own :attr:`MCP_PORT`: the
    origin is the address the VM is known to reach — it is where the agent, the
    workspace image and the hook package came from — while ``:8090`` is a second,
    unverified assumption that a release keeps open only for laptop clients.
    A CO-LOCATED Council keeps ``:8090``, which is exactly right there and does
    not depend on the ui container being up. Same rule as
    :func:`_migrate_off_internal_port`, which heals VMs installed before it.
    """
    host = host_of(council_host) or council_host
    if is_loopback_host(host):
        return f"http://{host}:{MCP_PORT}/mcp"
    return f"http://{host}/mcp"


def _load(path: Path) -> dict[str, Any]:
    """Read the existing config, or an empty document when unusable.

    A malformed file is NOT a reason to refuse to start — it is a reason to
    replace it with something the vendor CLI can load.
    """
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("mcp config unreadable — rewriting", path=str(path), error=str(exc))
        return {}
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("mcp config is not valid JSON — rewriting", path=str(path), error=str(exc))
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_atomic(path: Path, doc: dict[str, Any], *, mode: int = _FILE_MODE) -> None:
    """Replace ``path`` atomically so a crash never leaves a half-written config.

    ``mode`` is explicit because both files this module rewrites carry a
    credential and each has its own installed permissions to preserve — a
    reconciliation that quietly widened them would be a regression of its own.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".mcp-", suffix=".json")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
        # The file embeds a credential — never world-readable.
        tmp.chmod(mode)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# Where the browser tool writes its screenshots and traces.
#
# Outside every worktree on purpose. @playwright/mcp defaults to its cwd, which is
# the task's repository, so a run that verifies a UI change leaves its evidence
# staged for commit: measured 2026-07-31, twelve PNGs (01-homepage.png …
# 12-branch-suggested.png) sat in the task diff next to the two files the worker
# had actually changed.
#
# The flag was added to install-council-agent.sh and never arrived: the installer
# writes mcp.json ONCE, and the toolkit self-update ships wheels, not config. The
# live file on that VM was still the one stamped at install time four days
# earlier. Hence here — reconciliation runs on every agent start, so a config fix
# travels with the code that needs it.
PLAYWRIGHT_OUTPUT_DIR = "/var/lib/council-agent/browser-output"
_PLAYWRIGHT_KEY = "playwright"
_OUTPUT_DIR_FLAG = "--output-dir"


_NPX = "npx"
#: The CLI npm links for ``@playwright/mcp``, in the task image AND on the VM host.
_PLAYWRIGHT_BIN = "playwright-mcp"


def _join(first: str, second: str) -> str:
    if not first:
        return second
    if not second:
        return first
    return f"{first}; {second}"


def _migrate_off_npx(entry: dict[str, Any], args: list[str]) -> str:
    """Rewrite ``npx @playwright/mcp@X …`` to the installed binary. Returns what changed.

    ``npx pkg@VERSION`` resolves through the registry even when the package is
    installed globally — which it is, deliberately: the install script pre-installs
    it and says "so the worker's ``npx @playwright/mcp`` [resolves locally]". It does
    not. Measured with the network cut:

        npx @playwright/mcp@0.0.76 …  → npm error EAI_AGAIN registry.npmjs.org
        playwright-mcp …              → a clean initialize response

    So every browser-using turn depended on npmjs.org, inside the one code path
    whose job is verifying the user's change. It failed for hours on 2026-08-10.

    Migrated HERE and not only in the install script because that script writes
    ``mcp.json`` exactly once per VM; this module already reconciles the same file
    on every agent start, so existing VMs get the fix without a re-install.

    Only the shape this project ships is rewritten: an operator's own command, or an
    ``npx`` running some other server, is left alone.
    """
    if entry.get("command") != _NPX:
        return ""
    if not args or not args[0].startswith("@playwright/mcp"):
        return ""
    entry["command"] = _PLAYWRIGHT_BIN
    entry["args"] = args[1:]
    return "moved playwright off npx onto the installed binary"


#: The api-gateway's own port. Named here only so the hooks migration can
#: recognise it — nothing should be dialling it across a network.
API_PORT = 8000


def _strip_port(url: str) -> str:
    """``https://h:8090/mcp`` → ``https://h/mcp``; credentials and path kept."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host:
        return url
    netloc = f"[{host}]" if ":" in host else host
    if parts.username:
        credential = parts.username
        if parts.password:
            credential = f"{credential}:{parts.password}"
        netloc = f"{credential}@{netloc}"
    return urlunsplit(parts._replace(netloc=netloc))


def _port_of(url: str) -> int | None:
    try:
        return urlsplit(url).port
    except ValueError:
        return None


def _migrate_off_internal_port(entry: dict[str, Any], council_host: str) -> str:
    """Move a REMOTE Council endpoint off ``:8090`` onto the origin. What changed.

    ``:8090`` is mcp-server's own published port. It survives in a release only
    as a backward-compat door for laptop clients, it is plain
    HTTP, and it is a separate reachability assumption from the one address the
    VM is KNOWN to reach: the origin the installer downloaded the agent, the
    workspace image and the hook package from. ``ui`` nginx proxies ``/mcp`` to
    mcp-server, so the origin serves the same endpoint.

    Two shapes qualify, and only these:

    * **``https`` + ``:8090``** — self-contradictory whatever the deployment:
      that port speaks plain HTTP (``mcp-server`` publishes ``8090:8080``), so
      the TLS handshake can never complete. This is what the UI's own install
      one-liner produces, since it passes ``COUNCIL_SCHEME=https``.
    * **the agent's own Council host + ``:8090``** — the signature of the
      installer default (``${COUNCIL_SCHEME}://${COUNCIL_HOST}:8090/mcp``), not
      of a deliberate pin.

    Everything else is left alone: a loopback URL is the co-located dev stand
    where ``:8090`` is exactly right, and a third-party host on ``:8090`` is
    someone's own ingress, which is theirs to choose.

    Migrated HERE and not only in the install script for the reason this module
    already exists: the script writes ``mcp.json`` once per VM, this runs on
    every agent start, so a deployed VM heals without a re-install.
    """
    url = entry.get("url")
    if not isinstance(url, str) or not url or _port_of(url) != MCP_PORT:
        return ""
    host = (urlsplit(url).hostname or "").lower()
    if not host or is_loopback_host(host):
        return ""
    if urlsplit(url).scheme != "https" and host != host_of(council_host).lower():
        return ""
    entry["url"] = _strip_port(url)
    return "moved the ai-council endpoint off :8090 onto the Council origin"


def _hooks_config_changes(doc: dict[str, Any], jwt_token: str) -> list[str]:
    """Bring the hooks config in line in place; what changed, in words, one item per change."""
    changes = []
    api_url = doc.get("api_url")
    if isinstance(api_url, str) and api_url and _port_of(api_url) == API_PORT:
        host = urlsplit(api_url).hostname or ""
        if host and not is_loopback_host(host):
            doc["api_url"] = _strip_port(api_url)
            changes.append("moved the convention hooks' api_url off :8000 onto the Council origin")
    if jwt_token and doc.get("api_token") != jwt_token:
        doc["api_token"] = jwt_token
        changes.append("stamped the agent's current token into the convention hooks' config")
    return changes


def reconcile_hooks_config(path: Path, *, jwt_token: str = "") -> str:
    """Move the convention hooks' REST base off ``:8000``, stamp the agent's token. Returns what changed.

    The token is the MCP credential's case one file over: systemd hands the agent its JWT on every
    boot, and an upgrade of the installation may have renewed it since this file was written.

    A package somebody else owns is left alone: on a developer's machine the path is a link into a
    checkout, and a machine's token written through it would land in a file git tracks.

    Same install-time-state trap as the MCP credential, one file over: the
    installer writes ``api_url: ${SCHEME}://${HOST}:8000`` once, and ``:8000`` is
    the api-gateway's own port, which every release rebinds to ``127.0.0.1``
    (the release build does it, and its check holds it). On any released Council
    the VM's hooks therefore call an address that answers nobody, and conventions
    silently never arrive. The origin serves the same API through nginx
    (``location ^~ /api/``).

    A LOOPBACK api_url is left alone: that is the co-located dev stack, where
    ``:8000`` is published and correct.

    Never raises — hooks that keep a stale URL are better than an agent that
    refuses to boot.
    """
    if owned_elsewhere(path.parent.parent):
        return ""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("hooks config is not valid JSON — left alone", path=str(path))
        return ""
    if not isinstance(doc, dict):
        return ""
    changes = _hooks_config_changes(doc, jwt_token)
    if not changes:
        return ""
    try:
        _write_atomic(path, doc, mode=_HOOKS_FILE_MODE)
    except OSError as exc:
        logger.warning(
            "could not reconcile hooks config — convention delivery may stay broken",
            path=str(path), error=str(exc),
        )
        return ""
    return "; ".join(changes)


def _reconcile_playwright(servers: dict[str, Any]) -> str:
    """Point the browser tool's output outside the worktree. Returns what changed."""
    entry = servers.get(_PLAYWRIGHT_KEY)
    if not isinstance(entry, dict):
        return ""  # no browser tool configured — nothing to own
    raw_args = entry.get("args")
    if not isinstance(raw_args, list):
        return ""
    args = [str(a) for a in raw_args]
    migrated = _migrate_off_npx(entry, args)
    if migrated:
        args = [str(a) for a in entry["args"]]
    if _OUTPUT_DIR_FLAG in args:
        idx = args.index(_OUTPUT_DIR_FLAG)
        if idx + 1 < len(args) and args[idx + 1] == PLAYWRIGHT_OUTPUT_DIR:
            return migrated
        # An operator may have pointed it somewhere deliberate; only a value that
        # would land inside a task stand is ours to correct.
        if idx + 1 < len(args) and not args[idx + 1].startswith("/var/lib/council-agent/dev"):
            return migrated
        args[idx + 1] = PLAYWRIGHT_OUTPUT_DIR
        entry["args"] = args
        return _join(migrated, "redirected playwright output out of the worktree")
    entry["args"] = [*args, _OUTPUT_DIR_FLAG, PLAYWRIGHT_OUTPUT_DIR]
    return _join(migrated, "added the playwright output directory")

def reconcile_mcp_config(path: Path, *, council_host: str, jwt_token: str) -> str:
    """Stamp the agent's current credential into its MCP config.

    Preserves every other server and the operator-pinned ``url``; creates the
    whole ``ai-council`` entry when it is missing. Returns a short human-readable
    reason for what changed, or ``""`` when the file was already correct.

    Never raises: a workspace agent must still start when its MCP config cannot
    be written — the turn then surfaces the MCP error itself, which is strictly
    better than an agent that refuses to boot.
    """
    if not jwt_token:
        return ""
    try:
        doc = _load(path)
        raw_servers = doc.get("mcpServers")
        servers: dict[str, Any] = raw_servers if isinstance(raw_servers, dict) else {}
        if servers is not raw_servers:
            doc["mcpServers"] = servers

        raw_entry = servers.get(_SERVER_KEY)
        created = not isinstance(raw_entry, dict)
        entry: dict[str, Any] = (
            {"type": "http", "url": default_mcp_url(council_host)} if created else raw_entry
        )
        if created:
            servers[_SERVER_KEY] = entry

        raw_headers = entry.get("headers")
        headers: dict[str, Any] = raw_headers if isinstance(raw_headers, dict) else {}
        if headers is not raw_headers:
            entry["headers"] = headers

        # Done before the early return below: a config whose credential is already
        # correct still needs its browser output pointed out of the worktree and
        # its endpoint moved off the internal port.
        playwright_change = _reconcile_playwright(servers)
        url_change = "" if created else _migrate_off_internal_port(entry, council_host)
        other_changes = _join(url_change, playwright_change)

        expected = f"Bearer {jwt_token}"
        had_auth = headers.get("Authorization")
        if not created and had_auth == expected:
            if not other_changes:
                return ""
            _write_atomic(path, doc)
            return other_changes

        headers["Authorization"] = expected
        # An entry rebuilt from a non-dict value can also be missing its type.
        entry.setdefault("type", "http")
        entry.setdefault("url", default_mcp_url(council_host))

        _write_atomic(path, doc)
    except OSError as exc:
        logger.warning(
            "could not reconcile mcp config — workspace turns may have no "
            "knowledge base until this is fixed",
            path=str(path), error=str(exc),
        )
        return ""

    if created:
        reason = "added the ai-council server entry"
    elif not had_auth:
        reason = "added the missing Authorization header"
    else:
        reason = "refreshed a stale Authorization header"
    return _join(reason, other_changes)


#: How this project runs Playwright MCP, on a VM and on the Council host alike: headless (no
#: display), no sandbox (a non-root user without user namespaces), a fresh profile per session,
#: and chromium rather than @playwright/mcp's default branded-Chrome channel.
_BROWSER_FLAGS = ("--headless", "--no-sandbox", "--isolated", "--browser", "chromium")
_EXECUTABLE_FLAG = "--executable-path"


@dataclass(frozen=True)
class ShippedBrowser:
    """The browser tool an install carries itself (host-runtime, RN-5.4).

    ``command`` launches Playwright MCP on the shipped Node; ``executable`` is the chromium it
    starts — a launcher that hands chromium, and only chromium, the libraries shipped beside it.
    """

    command: str
    executable: str


def _shipped_entry(browser: ShippedBrowser) -> dict[str, Any]:
    return {
        "command": browser.command,
        "args": [*_BROWSER_FLAGS, _EXECUTABLE_FLAG, browser.executable, _OUTPUT_DIR_FLAG, PLAYWRIGHT_OUTPUT_DIR],
    }


def _point_at_shipped(entry: dict[str, Any], browser: ShippedBrowser) -> bool:
    """Move an existing entry onto the shipped launcher and chromium; True when it changed.

    Whatever else the entry carries (an operator's viewport, the output directory) stays.
    """
    raw = entry.get("args")
    args = [str(a) for a in raw] if isinstance(raw, list) else []
    if args and args[0].startswith("@playwright/mcp"):
        args = args[1:]  # the npx form names the package first; the launcher takes no package
    if _EXECUTABLE_FLAG not in args:
        args += [_EXECUTABLE_FLAG, browser.executable]
    elif args.index(_EXECUTABLE_FLAG) + 1 < len(args):
        args[args.index(_EXECUTABLE_FLAG) + 1] = browser.executable
    else:
        args.append(browser.executable)
    changed = entry.get("command") != browser.command or args != raw
    entry["command"], entry["args"] = browser.command, args
    return changed


def reconcile_shipped_browser(path: Path, browser: ShippedBrowser) -> str:
    """Own the ``playwright`` entry on an install that ships the browser. Returns what changed.

    The Council host has no installer that writes this entry: its browser comes in host-runtime,
    and the files move with each release. So it is written here, on every agent start, from the
    paths the unit names — created when missing, pointed back at the shipped files when it
    drifts, and never ``npx``, which asks the registry even for an installed package.

    Never raises, like ``reconcile_mcp_config``: an agent without its browser still runs tasks.
    """
    try:
        doc = _load(path)
        servers = doc.get("mcpServers")
        if not isinstance(servers, dict):
            servers = doc["mcpServers"] = {}
        entry = servers.get(_PLAYWRIGHT_KEY)
        if isinstance(entry, dict):
            if not _point_at_shipped(entry, browser):
                return ""
            change = "pointed the browser tool at the shipped launcher and chromium"
        else:
            servers[_PLAYWRIGHT_KEY] = _shipped_entry(browser)
            change = "added the shipped browser tool"
        _write_atomic(path, doc)
    except OSError as exc:
        logger.warning(
            "could not write the shipped browser tool into the mcp config — "
            "workspace turns run without a browser until this is fixed",
            path=str(path), error=str(exc),
        )
        return ""
    return change


#: Where host-runtime lands on every install: its venv is built for this path.
_HOST_RUNTIME_ROOT = "/opt/ai-council/"


def with_the_image_browser(source_text: str) -> str:
    """The agent's MCP config with the browser tool a task CONTAINER can start.

    ``reconcile_shipped_browser`` points the ``playwright`` entry at the launcher and chromium
    host-runtime ships, and those are files on the VM. A task container runs the workspace image:
    it has its own ``playwright-mcp`` and the chromium that version needs, and nothing under
    ``/opt/ai-council``, so the shipped path left every turn with ``playwright (failed)``.

    Only an entry on host-runtime's files moves: an operator's own command is theirs. What it does
    not do: check the image carries the tool. A task started from another image says so itself,
    as ``playwright (failed)``.
    """
    doc = json.loads(source_text)
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    entry = servers.get(_PLAYWRIGHT_KEY) if isinstance(servers, dict) else None
    if not isinstance(entry, dict) or not str(entry.get("command", "")).startswith(_HOST_RUNTIME_ROOT):
        return source_text
    raw = entry.get("args")
    args = [str(a) for a in raw] if isinstance(raw, list) else []
    if _EXECUTABLE_FLAG in args:
        flag_at = args.index(_EXECUTABLE_FLAG)
        del args[flag_at:flag_at + 2]
    entry["command"], entry["args"] = _PLAYWRIGHT_BIN, args
    return json.dumps(doc, indent=2) + "\n"
