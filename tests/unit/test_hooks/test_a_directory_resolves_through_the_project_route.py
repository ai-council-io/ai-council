"""A hook's directory resolves to a project through mcp-server (HK-1.2, step 5).

The hook sends the directory's name and the digest of the checkout's `origin` to
`GET <AI_COUNCIL_MCP_URL>/hooks/project` and caches matches for ten minutes and confirmed misses
for one minute. The rules themselves
are the server's and are tested there (`tests/unit/test_mcp_server/test_the_project_route_answers_a_hook.py`);
this file holds the machine's half: what the hook sends, what it keeps, under which key, and what it
does with a refusal.

The real context hook (`council-hooks context`) runs here on a Read, against real git checkouts and
a stand-in mcp-server whose project route is the real route handler (`project_route.py`), so a hook
that sent the wrong thing would be answered the way mcp-server would answer it. What the hook
resolved is read off the render request it then makes: the project it names and the path it asks
about (the render's `path`, behind the repository's prefix).
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ai_council_shared.repo_identity import identity_digest, repository_identity

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks import project_route
from tests.unit.test_hooks.program_place import place

A = "11111111-2222-3333-4444-555555555555"
B = "22222222-3333-4444-5555-666666666666"

LISTING = {
    "projects": [
        {"id": A, "name": "billing", "repository_url": "",
         "repositories": [{"name": "payments-core", "canonical_url": "https://forge.example.com/team/payments-core"}]},
        {"id": B, "name": "suite", "repository_url": "",
         "repositories": [{"name": "suite-api", "canonical_url": "https://forge.example.com/team/suite-api"},
                          {"name": "suite-web", "canonical_url": "https://forge.example.com/team/suite-web"}]},
    ],
}

#: An empty render, as the file-context route answers when it has nothing to say.
EMPTY_RENDER = json.dumps({"text": "", "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": None})


def _checkout(where: Path, origin: str | None) -> Path:
    where.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(where)], check=True)  # noqa: S607
    if origin:
        subprocess.run(["git", "-C", str(where), "remote", "add", "origin", origin], check=True)  # noqa: S607
    return where


class _Stand:
    """mcp-server as the hook asks it: the project route over the test's listing, and the render
    route, which records every request and answers ``render_status``."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.listing = tmp_path / "listing.json"
        self.listing.write_text(json.dumps(LISTING), encoding="utf-8")
        self.queries: list[str] = []
        self.bodies: list[dict[str, object]] = []
        self.render_status = 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stand = self

        class Council(BaseHTTPRequestHandler):
            def _reply(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
                if urlsplit(self.path).path != project_route.ROUTE:
                    return self._reply(404, b"{}")
                stand.queries.append(urlsplit(self.path).query)
                auth = self.headers.get("Authorization", "")
                return self._reply(*project_route._answer(stand.listing, f"http://x{self.path}", auth))  # noqa: SLF001

            def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                asked = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("path", [""])[0]
                stand.bodies.append({**json.loads(body or b"{}"), "path": asked})
                return self._reply(stand.render_status, EMPTY_RENDER.encode())

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
                """Quiet."""

        return Council

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def resolve(self, directory: Path, *, named: str = "", token: str = "stub-token") -> dict[str, str]:
        """One Read of a file in ``directory`` through the context hook: the project it resolved
        (`id`, "" for none), the path it asked about behind the repository's prefix (`path`) and the
        resolution it keeps (`cache`)."""
        (directory / "x.py").write_text("x = 1\n", encoding="utf-8")
        env = {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"),
            **hook_isolation_env(),
            "AI_COUNCIL_HOOKS_ROOT": str(self.tmp / "hooks-root"),
            "CLAUDE_PROJECT_DIR": str(directory),
            "AI_COUNCIL_TOKEN": token, "AI_COUNCIL_URL": self.url, "AI_COUNCIL_MCP_URL": f"{self.url}/mcp",
            "AI_COUNCIL_RETRIES": "0", "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            **({"AI_COUNCIL_PROJECT_NAME": named} if named else {}),
        }
        posted = len(self.bodies)
        done = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(program()), "--agent", "claude-code", "context"],
            input=json.dumps({
                "hook_event_name": "PreToolUse", "session_id": f"resolve-{uuid.uuid4().hex}",
                "cwd": str(directory), "tool_name": "Read", "tool_input": {"file_path": str(directory / "x.py")},
            }),
            capture_output=True, text=True, check=False, timeout=60, env=env, cwd=directory,
        )
        assert done.returncode == 0, done.stderr
        sent = self.bodies[posted:]
        return {
            "id": str(sent[-1]["project"]) if sent else "",
            "path": str(sent[-1]["path"]) if sent else "",
            "cache": str(place("project-resolution", str(directory), named or directory.name, env=env)),
        }

    def asked(self) -> list[dict[str, str]]:
        return [{k: v[0] for k, v in parse_qs(q, keep_blank_values=True).items()} for q in self.queries]


def _stand(tmp_path: Path) -> _Stand:
    stand = _Stand(tmp_path)
    weakref.finalize(stand, stand.close)
    return stand


def _digest(url: str) -> str:
    return identity_digest(repository_identity(url))


def test_a_folder_named_after_its_project_resolves_and_sends_no_remote_it_does_not_have(tmp_path: Path) -> None:
    stand = _stand(tmp_path)
    folder = tmp_path / "billing"
    folder.mkdir()

    got = stand.resolve(folder)

    assert (got["id"], got["path"]) == (A, "x.py")
    assert stand.asked() == [{"name": "billing", "remote": ""}], "a folder outside git has no origin to send"


def test_a_checkout_is_known_by_its_origin_whatever_its_folder_is_called(tmp_path: Path) -> None:
    """The case the remote rule exists for; without it this folder names nothing."""
    stand = _stand(tmp_path)
    checkout = _checkout(tmp_path / "my-copy", "git@forge.example.com:team/suite-web.git")

    got = stand.resolve(checkout)

    assert (got["id"], got["path"]) == (B, "suite-web/x.py")
    assert stand.asked() == [{"name": "my-copy", "remote": _digest("https://forge.example.com/team/suite-web")}]
    assert "forge.example.com" not in stand.queries[0], "the address itself never leaves the machine — only its digest"


def test_two_checkouts_of_one_name_keep_two_answers(tmp_path: Path) -> None:
    """The cache is keyed by the directory, not its name: the answer reads the remote, and two
    folders called `work` can be two projects. Keyed by the name, the second would get the first's."""
    stand = _stand(tmp_path)
    first = _checkout(tmp_path / "one" / "work", "https://forge.example.com/team/payments-core")
    second = _checkout(tmp_path / "two" / "work", "https://forge.example.com/team/suite-api")

    assert stand.resolve(first)["id"] == A
    assert stand.resolve(second)["id"] == B
    assert stand.resolve(first)["id"] == A, "and the first keeps its own"
    assert len(stand.asked()) == 2, "the third resolution is the first one's cache"


def test_a_resolution_is_kept_and_not_asked_again(tmp_path: Path) -> None:
    stand = _stand(tmp_path)
    folder = tmp_path / "billing"
    folder.mkdir()

    first, again = stand.resolve(folder), stand.resolve(folder)

    assert first["id"] == again["id"] == A
    assert len(stand.asked()) == 1
    assert Path(again["cache"]).read_text(encoding="utf-8").strip() == A


def test_a_stand_names_its_project_and_sends_no_remote(tmp_path: Path) -> None:
    """A workspace stand sets `AI_COUNCIL_PROJECT_NAME`: what it asked is that name, not what its
    working directory happens to be a clone of."""
    stand = _stand(tmp_path)
    workdir = _checkout(tmp_path / "task-1", "https://forge.example.com/team/suite-api")

    got = stand.resolve(workdir, named="billing")

    assert got["id"] == A
    assert stand.asked() == [{"name": "billing", "remote": ""}]


def test_a_directory_nobody_can_see_is_asked_about_again_only_after_its_miss_expires(tmp_path: Path) -> None:
    stand = _stand(tmp_path)
    folder = tmp_path / "nobody"
    folder.mkdir()

    got = stand.resolve(folder)

    assert got["id"] == ""
    stand.listing.write_text(json.dumps({"projects": [{"id": A, "name": "nobody"}]}), encoding="utf-8")
    assert stand.resolve(folder)["id"] == ""
    assert len(stand.asked()) == 1, "the route's 404 was a confirmed miss"

    expired = time.time() - 61
    os.utime(got["cache"], (expired, expired))
    assert stand.resolve(folder)["id"] == A
    assert len(stand.asked()) == 2


def test_a_changed_origin_can_resolve_before_a_miss_expires(tmp_path: Path) -> None:
    stand = _stand(tmp_path)
    folder = _checkout(tmp_path / "nobody", None)
    assert stand.resolve(folder)["id"] == ""

    subprocess.run(  # noqa: S607
        ["git", "-C", str(folder), "remote", "add", "origin", "https://forge.example.com/team/suite-api"],
        check=True,
    )
    assert stand.resolve(folder)["id"] == B
    assert len(stand.asked()) == 2


def test_a_miss_for_one_credential_does_not_hide_a_project_from_another(tmp_path: Path) -> None:
    stand = _stand(tmp_path)
    folder = tmp_path / "nobody"
    folder.mkdir()
    assert stand.resolve(folder)["id"] == ""

    stand.listing.write_text(json.dumps({"projects": [{"id": A, "name": "nobody"}]}), encoding="utf-8")
    assert stand.resolve(folder, token="another-token")["id"] == A
    assert len(stand.asked()) == 2


def test_a_404_from_a_read_drops_the_resolution_this_directory_read(tmp_path: Path) -> None:
    """A 404 from the render (a project deleted since) drops the cached project: the file it drops
    must be the one this resolution read, under its directory's key."""
    stand = _stand(tmp_path)
    folder = tmp_path / "billing"
    folder.mkdir()
    assert Path(stand.resolve(folder)["cache"]).exists(), "control: the resolution is kept on a 200"

    stand.render_status = 404
    got = stand.resolve(folder)

    assert got["id"] == A
    assert not Path(got["cache"]).exists()


def test_a_path_too_long_for_a_file_name_keeps_its_answer_under_a_digest(tmp_path: Path) -> None:
    """The key is spelt from the path itself (no process on the path every hook call takes); a path
    whose spelling would not fit a file name is keyed by its digest, and still resolves once."""
    stand = _stand(tmp_path)
    deep = tmp_path.joinpath(*(["a-rather-long-directory-name"] * 9), "billing")
    deep.mkdir(parents=True)

    first, again = stand.resolve(deep), stand.resolve(deep)

    assert first["id"] == again["id"] == A
    assert len(stand.asked()) == 1
    assert len(Path(again["cache"]).name) < 255
    assert str(deep).replace("/", "%") not in Path(again["cache"]).name, "this path is keyed by its digest"
