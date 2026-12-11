#!/usr/bin/env python3
"""Drive the REAL stdio bridge against the running mcp-server for gate leg 16zn (knowledge-files-leg.sh).

NOT an entry point of the gate: the leg calls it and turns its lines into PASS/FAIL. Standard library
only. What it does, in a scratch directory it is given:

    ok.json        a small file with a nonce        -> dry_run; the answer must carry received="checked"
                                                       and the sha256 of the bytes on disk
    ten-times.txt  HEADROOM x LARGEST_KNOWLEDGE_FILE_BYTES of text (tests/scale_profile.py)
                                                    -> dry_run; must cross the HTTP transport and the
                                                       server's assembly whole
    api_token.txt  a data file named after a token  -> must be refused by the bridge's name rule

Every call is a dry run: nothing is written to the base, so the leg seeds nothing it must clean up
except its scratch files, which the leg removes.

What it cannot see: the walls past mcp-server (gateway, graph-service, Neo4j, the indexer) — a dry
run never reaches them; ADR-225 records the live writes that measured them. The bridge names its
calls `interactive`, so MCP Live counts these three as such.

Prints one line per marker, ``<marker>\t<PASS|FAIL>\t<detail>``, or one ``dialogue\tFAIL\t<cause>``
when the bridge could not be talked to at all. Always exits 0.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

TIMEOUT_S = 180
HEADER = {"title": "smoke 16zn - knowledge files leg, a dry run never stored", "type": "note",
          "affected_patterns": [], "lead": "Smoke probe.", "about": "Leg 16zn.", "refs": "`ADR-225`"}


def _profile_bytes(repo: Path) -> int:
    """HEADROOM x LARGEST_KNOWLEDGE_FILE_BYTES, read from the profile the unit tests read."""
    text = (repo / "tests" / "scale_profile.py").read_text(encoding="utf-8")
    largest = re.search(r"^LARGEST_KNOWLEDGE_FILE_BYTES\s*=\s*([\d_]+)", text, re.M)
    headroom = re.search(r"^HEADROOM\s*=\s*(\d+)", text, re.M)
    if not largest or not headroom:
        raise ValueError("tests/scale_profile.py names no LARGEST_KNOWLEDGE_FILE_BYTES or HEADROOM")
    return int(headroom.group(1)) * int(largest.group(1).replace("_", ""))


def _seed(work: Path, size: int) -> dict[str, Path]:
    ok = work / "ok.json"
    ok.write_text(json.dumps({"leg": "16zn", "nonce": uuid.uuid4().hex, "цена": 112.88}) + "\n", encoding="utf-8")
    line = "+        // мерило 16zn: строка диффа задачи, как в самом большом файле переноса\n".encode()
    big = work / "ten-times.txt"
    big.write_bytes(line * (size // len(line) + 1))
    named = work / "api_token.txt"
    named.write_text("opaque\n", encoding="utf-8")
    return {"ok": ok, "big": big, "named": named}


class _Bridge:
    def __init__(self, bridge: str, url: str, token: str, work: Path) -> None:
        env = {**os.environ, "AI_COUNCIL_MCP_URL": url, "AI_COUNCIL_MCP_TOKEN": token}
        self.proc = subprocess.Popen(  # noqa: S603 — fixed argv: the hook program and its bridge service
            [bridge, "mcp-bridge"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=env, cwd=str(work),
        )
        self.lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.next_id = 0

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)

    def send(self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False) -> Any:  # noqa: ANN401
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return None if notify else self._answer(self.next_id)

    def _answer(self, wanted: int) -> dict[str, Any]:
        while True:
            answer = json.loads(self.lines.get(timeout=TIMEOUT_S))
            if answer.get("id") == wanted:
                return answer

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def _text(answer: dict[str, Any]) -> str:
    if "error" in answer:
        return "JSON-RPC error: " + str(answer["error"].get("message", answer["error"]))
    return "".join(c.get("text", "") for c in (answer.get("result") or {}).get("content") or [])


def _call(bridge: _Bridge, project: str, path: Path) -> str:
    return _text(bridge.send("tools/call", {"name": "store_knowledge_files", "arguments": {
        "project": project, "dry_run": True, "header": HEADER, "files": [{"path": str(path)}]}}))


def _judge(files: dict[str, Path], answers: dict[str, str], size: int) -> list[tuple[str, bool, str]]:
    digest = hashlib.sha256(files["ok"].read_bytes()).hexdigest()
    ok, big, named = answers["ok"], answers["big"], answers["named"]
    body = re.search(r'body_bytes="(\d+)"', big)
    return [
        ("knowledge-files[read-by-the-bridge]",
         'dry_run="true"' in ok and 'received="checked"' in ok and f'sha256="{digest}"' in ok,
         f"sha256 {digest[:16]} of the file on disk" if 'received="checked"' in ok else ok[:300]),
        ("knowledge-files[ten-times-crosses]",
         'received="checked"' in big and bool(body) and int(body.group(1)) >= size,
         f"{size} bytes of file, body {body.group(1)} bytes" if body else big[:300]),
        ("knowledge-files[refused-by-name]",
         "forbidden-name" in named and "Nothing was written" in named, named[:300]),
    ]


def main() -> None:
    bridge, url, token, project, work_dir, repo = sys.argv[1:7]
    work = Path(work_dir)
    try:
        size = _profile_bytes(Path(repo))
        files = _seed(work, size)
        talk = _Bridge(bridge, url, token, work)
        try:
            talk.send("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                     "clientInfo": {"name": "smoke-16zn", "version": "0"}})
            talk.send("notifications/initialized", notify=True)
            answers = {name: _call(talk, project, path) for name, path in files.items()}
        finally:
            talk.close()
    except Exception as exc:  # noqa: BLE001 — every failure becomes a line the leg reports
        print(f"dialogue\tFAIL\t{type(exc).__name__}: {exc}"[:400])
        return
    for marker, passed, detail in _judge(files, answers, size):
        print(f"{marker}\t{'PASS' if passed else 'FAIL'}\t{detail}".replace("\n", " "))


if __name__ == "__main__":
    main()
