"""The stand the delivery benchmark runs against, set up and checked before a model run is spent.

`ensure` makes the fixture a project of the local Council (`delivery-bench`), analyses it so the
planted knowledge can bind to its files, and plants the rules and entries of `tasks.py`. `verify`
then drives the REAL hooks of this machine over each task file — the context hook
(`council-hooks context`) before a Read, then the delivery hook (`council-hooks deliver-to-agent`) on the
next call — and requires
what every run depends on: the file's context is wider than the inline channel (so it takes item
1's road), and the refusal hands over the task's key entry WHOLE. A stand that fails this would
spend every run measuring nothing.

## What it does NOT do

- Touch any project but its own: everything it creates or retires is in `delivery-bench`. Re-running
  it adds only what is missing (a rule's name answers 409 when it exists; an entry is looked up by
  its title under the bench's tag) and soft-deletes an entry of the bench's tag the tasks no longer
  plant. Rules are only added: a rule the tasks stop planting stays until removed by hand.
- Use the hooks' live state: `verify` runs them under a private state root and a session id of
  its own, so no live session's queue, window or ledger is read or written.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from ai_council_eval.delivery_bench import fixture, tasks
from ai_council_eval.delivery_bench.runner import CONTEXT_HOOK, DELIVERY_HOOK, REPO, hook_command

TAG = "delivery-bench"
#: Where the stand's containers see this machine's projects directory (compose: `/projects`, ro).
STAND_PROJECTS = "/projects"
HOST_PROJECTS = REPO.parent


def _settings_env() -> dict[str, str]:
    try:
        with open(os.path.expanduser("~/.claude/settings.json"), encoding="utf-8") as fh:
            env = json.load(fh).get("env") or {}
        return {str(k): str(v) for k, v in env.items()}
    except (OSError, ValueError):
        return {}


def api() -> tuple[str, str]:
    """The Council and the token this machine's hooks use: the environment, else the client's settings."""
    settings = _settings_env()
    base = os.environ.get("AI_COUNCIL_URL") or settings.get("AI_COUNCIL_URL") or "http://localhost"
    token = os.environ.get("AI_COUNCIL_API_TOKEN") or settings.get("AI_COUNCIL_API_TOKEN") or ""
    if not token:
        raise SystemExit("no AI_COUNCIL_API_TOKEN in the environment or ~/.claude/settings.json")
    return base.rstrip("/"), token


def call(method: str, path: str, body: object | None = None, timeout: float = 60.0) -> tuple[int, object]:
    base, token = api()
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 — the local Council this machine's hooks talk to
        f"{base}/api/v1{path}", data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else {}
        except ValueError:
            return exc.code, {"detail": raw.decode(errors="replace")[:500]}


def project_dir(root: Path) -> Path:
    return root / "project" / tasks.PROJECT


def ensure_project(root: Path) -> str:
    """The stand project's id: the fixture committed under `root`, registered once."""
    source = project_dir(root)
    if not source.exists():
        fixture.materialize(source)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.email=bench@localhost", "-c", "user.name=delivery-bench",
                      "commit", "-q", "-m", f"fixture {fixture.digest()}"]):
            subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)  # noqa: S603, S607
    _, listing = call("GET", "/projects")
    projects = listing.get("projects", []) if isinstance(listing, dict) else listing
    for p in projects if isinstance(projects, list) else []:
        if isinstance(p, dict) and p.get("name") == tasks.PROJECT:
            return str(p["id"])
    stand_path = f"{STAND_PROJECTS}/{source.relative_to(HOST_PROJECTS)}"
    status, created = call("POST", "/projects", {"name": tasks.PROJECT, "repository_url": stand_path,
                                                 "language": "python"})
    if status != 201 or not isinstance(created, dict) or not created.get("id"):
        raise SystemExit(f"could not create the stand project ({status}): {created}")
    return str(created["id"])


def analyse(project_id: str, timeout_s: float = 1800.0) -> str:
    status, job = call("POST", "/analysis", {"project_id": project_id})
    job_id = job.get("job_id") if isinstance(job, dict) else None
    if not job_id:
        raise SystemExit(f"the analysis did not start ({status}): {job}")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        _, state = call("GET", f"/analysis/{job_id}")
        value = str(state.get("status", "")).upper() if isinstance(state, dict) else ""
        if value in ("COMPLETED", "FAILED", "CANCELLED"):
            if value != "COMPLETED":
                raise SystemExit(f"the analysis of the stand project ended {value}: {state}")
            return str(job_id)
        time.sleep(10)
    raise SystemExit(f"the analysis of the stand project did not finish in {timeout_s:.0f}s")


def plant(project_id: str) -> dict[str, object]:
    """The planted rules and entries; what already exists is kept, never written twice."""
    rules: list[str] = []
    for rule in tasks.PLANTED_RULES:
        status, answer = call("POST", f"/projects/{project_id}/conventions", {**rule, "audience": "authoring"})
        if status in (200, 201):
            named = (answer.get("fqn") or answer.get("name")) if isinstance(answer, dict) else None
            rules.append(str(named or rule["name"]))
        elif status == 409:
            rules.append(str(rule["name"]))
        else:
            raise SystemExit(f"rule {rule['name']!r} was refused ({status}): {answer}")
    _, listing = call("GET", f"/projects/{project_id}/knowledge?tags={TAG}&limit=100")
    items = listing.get("entries", []) if isinstance(listing, dict) else listing
    have = {str(e.get("title")): str(e.get("fqn")) for e in (items if isinstance(items, list) else [])
            if isinstance(e, dict)}
    entries: dict[str, str] = {}
    # The stand holds exactly what `tasks.py` plants: an entry of the bench's own tag that the tasks no
    # longer name — a key fact that was replaced — is retired (a soft delete), or runs would read two.
    planted_titles = {str(e["title"]) for e in tasks.PLANTED_KNOWLEDGE}
    for title, fqn in have.items():
        if title not in planted_titles:
            status, answer = call("DELETE", f"/projects/{project_id}/knowledge/{fqn}")
            if status not in (200, 204):
                raise SystemExit(f"could not retire {title!r} ({status}): {answer}")
    for entry in tasks.PLANTED_KNOWLEDGE:
        title = str(entry["title"])
        if title in have:
            entries[title] = have[title]
            continue
        status, answer = call("POST", f"/projects/{project_id}/knowledge", {
            "type": entry["type"], "title": title, "content": entry["content"], "format": "markdown",
            "tags": [TAG], "affected_patterns": [entry["file"]],
        })
        if status not in (200, 201) or not isinstance(answer, dict):
            raise SystemExit(f"entry {title!r} was refused ({status}): {answer}")
        entries[title] = str(answer.get("fqn") or "")
    return {"rules": rules, "entries": entries}


def _hook(script: str, payload: dict[str, object], env: dict[str, str], cwd: Path) -> str:
    """The text the MODEL would read from one hook run — decoded out of the hook's JSON, never the raw
    bytes: the hook escapes non-ASCII (`—` is `\\u2014` on the wire), and a check matching the raw
    output misses every sentence that holds a dash."""
    proc = subprocess.run(  # noqa: S603
        hook_command(script), input=json.dumps(payload), capture_output=True, text=True,
        env=env, cwd=cwd, timeout=120, check=False,
    )
    try:
        out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except ValueError:
        return proc.stdout
    specific = out.get("hookSpecificOutput") if isinstance(out, dict) else None
    if not isinstance(specific, dict):
        return ""
    return str(specific.get("additionalContext") or specific.get("permissionDecisionReason") or "")


def verify(root: Path) -> dict[str, dict[str, object]]:
    """Per task, the queue's road driven through the real hooks: does the file's context take it, and
    does the task's key entry arrive whole when the drain hands it over?"""
    out: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory(prefix="delivery-bench-verify-") as scratch:
        base = Path(scratch)
        work = base / tasks.PROJECT
        fixture.materialize(work)
        env = {**os.environ, "AI_COUNCIL_STATE_ROOT": str(base / "state"), "AI_COUNCIL_KB_GATE_ENABLED": "false",
               "AI_COUNCIL_RECALL_ENABLED": "false", "AI_COUNCIL_REANALYZE_ENABLED": "false",
               "CLAUDE_PROJECT_DIR": str(work)}
        for task in tasks.TASKS.values():
            key = next(k for k in tasks.planted_for(task.file) if k["key"])
            first_sentence = str(key["content"]).split(".")[0]
            session = f"bench-verify-{uuid.uuid4().hex[:12]}"
            common: dict[str, object] = {"session_id": session, "cwd": str(work),
                                         "transcript_path": str(base / f"{session}.jsonl")}

            def call_hook(script: str, event: str, tool: str, use: str, file: str = "",
                          common_: dict[str, object] = common) -> str:
                body: dict[str, object] = {
                    **common_, "hook_event_name": event, "tool_name": tool, "tool_use_id": use,
                    "tool_input": {"file_path": str(work / file)} if file else {},
                }
                return _hook(script, body, env, work)

            # Before the call, as the installer registers the context hook since 2026-10-28.
            read = call_hook(CONTEXT_HOOK, "PreToolUse", "Read", f"toolu_verify_{task.name}", task.file)
            # The next call the drain is registered on (`council-hooks deliver-to-agent` in
            # hook-registrations.json) takes the queue.
            handed = call_hook(DELIVERY_HOOK, "PreToolUse", "Read", "toolu_verify_next")
            tail = handed.split(str(key["title"]))[-1][:600] if str(key["title"]) in handed else ""
            out[task.name] = {
                "A_queued": "queued WHOLE" in read,
                "A_key_whole": bool(tail) and first_sentence in handed and "NOT the whole of it" not in tail,
                "A_chars": len(handed),
            }
    return out
