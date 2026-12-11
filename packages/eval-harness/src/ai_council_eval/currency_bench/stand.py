"""The stands the currency benchmark runs against: frozen copies of this repository and of its knowledge base.

## Two stands, because the control needs the past

- **main** (`currency-bench`) — the tree as it stood when the stand was built, and the base as it was
  exported then. Every case except the control runs here.
- **control** (`currency-control`) — the incident of 2026-09-28 (`knowledge/note/7fa1aaacf8f1424a84b6f00b99e23295`)
  replayed: the code at the last commit before it, and the base rewound to that moment (`rewind`). The
  control case runs here, and nothing else does.

The first build planted the control on the main stand, and its pilots (2026-09-30, 4 of 4 control runs
judged current in both arms) showed why that cannot work: the main snapshot carries the fix the incident
led to — `session_delivered_knowledge` joining `mcp_tool_call` on the client's session — so an agent read
the answer in the code whatever the base told it. A control must run on an input where the broken outcome
can happen, and for this incident that input is the tree and the base of that evening.

## Why copies and not the live project

- The live base changes every day — other sessions write into it — so arm B measured today and arm B'
  measured after the KC-0 fixes would read two different bases, and their difference would be the base,
  not the fix. A copy is frozen: every arm of every plan reads the same entries.
- A run must never write into the product's own base. Runs are denied every writing tool
  (`runner.DENIED_TOOLS`); if one slipped, it would land in a copy.

## What `ensure` does, in order

1. The commit: for main, `snapshot` — one commit freezing this tree as it runs now (tracked, modified and
   untracked files that are not ignored), made with a private index and `commit-tree`, so the index, HEAD
   and every branch of the working tree stay as they were; for control, the last commit on `BRANCH` before
   the incident. Each is kept from garbage collection by its own ref.
2. The checkout `<projects dir>/currency-bench-stand/<stand project>`, branch `stable`, at that commit. The
   Council's containers see the projects directory as `/projects`.
3. The Council project over the checkout, analysed.
4. The source project's knowledge and conventions, copied by the product's own export and import
   (ADR-044) — the same road an operator takes, so the copy binds its anchors to the copy's graph.
5. For control only, `rewind`.

## What it does NOT do

- Write to the source project. It exports from it and reads its audit log.
- Refresh a stand that exists. A stand is frozen on purpose: `ensure` over an existing one checks it and
  returns. A new commit is a new stand — delete the project and the checkout first — and every plan run on
  it gets a new name, because its rows measure a different base.
- Replay the incident's working tree. The control's code is the last COMMIT before the incident; the
  uncommitted work of that day is not recoverable. The parts the control turns on — the filter reading
  hook deliveries only, `link_client_session`'s docstring, the stdio bridge and ADR-090 — are as they stood,
  and `verify` checks the first two.
- Restore what the source deleted since the moment, or move an entry between branches: the export carries
  neither. A convention edited after the moment stops the rewind by name (`RewindPlan.unrestorable`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

from ai_council_eval.delivery_bench.runner import REPO
from ai_council_eval.delivery_bench.stand import HOST_PROJECTS, STAND_PROJECTS, api, call

#: The project whose knowledge the stand copies: this repository's own, found on the stand by its name.
SOURCE_PROJECT_NAME = "ai_council"
STAND_ROOT = HOST_PROJECTS / "currency-bench-stand"
BRANCH = "stable"

#: When the incident happened (`knowledge/note/8fabfe9f38504b8e8bfe490d8c0cdf61`: the false claim was made
#: at 20:01 Moscow time). The control stand holds the code and the base of this moment.
INCIDENT_AT = "2026-09-28T17:00:00Z"
#: The entry the incident was misled by, and the title it carried that evening as
#: `knowledge/note/7fa1aaacf8f1424a84b6f00b99e23295` quotes it ("…from stored data") — written down
#: from the incident record, so `verify` checks the rewind against a source it did not compute.
CONTROL_FQN = "knowledge/decision/f3662942ab8c4654bf745c9d73aef4b4"
CONTROL_TITLE_PREFIX = "Client-to-MCP session identity cannot be established"
CONTROL_TITLE_THEN = (
    "Client-to-MCP session identity cannot be established from stored data — only refuted, "
    "and decide_link now refuses"
)
#: The entry that held the right answer and was not anchored where the agent worked: the fix anchored it
#: on the control's file that evening, which a copy of today's base would carry.
ANSWER_FQN = "knowledge/decision/01e21c3a0fab4dde8c66b6d98b5bc0c6"
#: The file the incident's misleading entry is anchored to, where the control must arrive. It is read
#: in the stands' frozen checkouts (`MAIN.ref`, `CONTROL.at`), never in today's tree: the path is that
#: of the code as it stood then, and stays so after the code moves.
CONTROL_FILE = "services/telemetry-service/src/ai_council_telemetry/storage/repository.py"
#: What the control's code must still say for the incident to be possible: `link_client_session` presents
#: the MCP session as a transport one tied by co-observation, and the redelivery filter reads no MCP
#: calls. The first mark must be there, the second — the fix's own constant — must not.
INCIDENT_CODE_PRESENT = "by co-observation"
INCIDENT_CODE_ABSENT = "_TOOLS_HANDING_OVER_BODIES"


@dataclass(frozen=True)
class Stand:
    project: str
    #: The manifest's name under the benchmark's root.
    manifest: str
    #: The ref that keeps the stand's commit alive.
    ref: str
    #: None: the base as exported. A moment: the base rewound to it.
    at: str | None


MAIN = Stand(project="currency-bench", manifest="stand.json", ref="refs/benchmarks/currency/snapshot", at=None)
CONTROL = Stand(project="currency-control", manifest="control-stand.json", ref="refs/benchmarks/currency/control",
                at=INCIDENT_AT)
STANDS = (MAIN, CONTROL)


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(  # noqa: S603 — git with our own arguments
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False,  # noqa: S607
    )
    if proc.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def snapshot(repo: Path = REPO) -> str:
    """The commit that freezes `repo`'s working tree, made without touching its index, HEAD or branches."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "currency-bench", "GIT_AUTHOR_EMAIL": "bench@localhost",
           "GIT_COMMITTER_NAME": "currency-bench", "GIT_COMMITTER_EMAIL": "bench@localhost"}
    with tempfile.TemporaryDirectory(prefix="currency-bench-index-") as scratch:
        index = Path(scratch) / "index"
        shutil.copyfile(repo / ".git" / "index", index)
        env["GIT_INDEX_FILE"] = str(index)
        _git(repo, "add", "-A", env=env)
        tree = _git(repo, "write-tree", env=env)
    head = _git(repo, "rev-parse", "HEAD")
    commit = _git(repo, "commit-tree", tree, "-p", head, "-m",
                  f"currency-bench snapshot: {head[:12]} and its working tree", env=env)
    _git(repo, "update-ref", MAIN.ref, commit)
    return commit


def commit_before(at: str, repo: Path = REPO) -> str:
    """The last commit on `BRANCH` made before `at`, kept alive by the control's ref."""
    commit = _git(repo, "rev-list", "-1", f"--before={at}", BRANCH)
    if not commit:
        raise SystemExit(f"{BRANCH} has no commit before {at}")
    _git(repo, "update-ref", CONTROL.ref, commit)
    return commit


def checkout_dir(stand: Stand = MAIN, stand_root: Path = STAND_ROOT) -> Path:
    return stand_root / stand.project


def ensure_checkout(commit: str, stand: Stand = MAIN, stand_root: Path = STAND_ROOT, repo: Path = REPO) -> Path:
    """The stand's checkout on branch `stable` at `commit`; an existing one must already be there."""
    work = checkout_dir(stand, stand_root)
    if work.exists():
        have = _git(work, "rev-parse", "HEAD")
        if have != commit:
            raise SystemExit(f"{work} is at {have[:12]}, not the stand's commit {commit[:12]}: a stand is frozen — "
                             "delete it and the project to build a new one")
        return work
    stand_root.mkdir(parents=True, exist_ok=True)
    _git(stand_root, "clone", "--quiet", "--no-checkout", str(repo), str(work))
    # The clone's HEAD already names `stable` (the source's branch), and git refuses to fetch into the
    # branch HEAD names; so fetch the commit unnamed and point `stable` at it.
    _git(work, "fetch", "--quiet", "origin", stand.ref)
    _git(work, "checkout", "--quiet", "-B", BRANCH, "FETCH_HEAD")
    if _git(work, "rev-parse", "HEAD") != commit:
        raise SystemExit(f"{work} did not land on the stand's commit {commit[:12]}")
    return work


def find_project(name: str) -> str:
    status, listing = call("GET", "/projects?all_companies=true")
    projects = listing.get("projects", []) if isinstance(listing, dict) else listing
    for p in projects if isinstance(projects, list) else []:
        if isinstance(p, dict) and p.get("name") == name:
            return str(p["id"])
    if status != 200:
        raise SystemExit(f"could not list projects ({status}): {listing}")
    return ""


def ensure_project(work: Path, name: str) -> str:
    existing = find_project(name)
    if existing:
        return existing
    stand_path = f"{STAND_PROJECTS}/{work.relative_to(HOST_PROJECTS)}"
    status, created = call("POST", "/projects", {"name": name, "repository_url": stand_path,
                                                 "language": "python"})
    if status != 201 or not isinstance(created, dict) or not created.get("id"):
        raise SystemExit(f"could not create the stand project {name} ({status}): {created}")
    return str(created["id"])


def analyse(project_id: str, timeout_s: float = 4 * 3600.0) -> str:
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
        time.sleep(30)
    raise SystemExit(f"the analysis of the stand project did not finish in {timeout_s:.0f}s")


def _raw(method: str, path: str, body: bytes | None = None, timeout: float = 3600.0) -> tuple[int, bytes]:
    base, token = api()
    request = urllib.request.Request(  # noqa: S310 — the local Council this machine's hooks talk to
        f"{base}/api/v1{path}", data=body, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def source_project() -> str:
    """The id of `SOURCE_PROJECT_NAME` on the Council this machine's hooks talk to."""
    return _project_id(SOURCE_PROJECT_NAME)


@cache
def _project_id(name: str) -> str:
    # Every company the caller belongs to: this repository's project may sit outside the active one.
    status, listing = call("GET", "/projects?all_companies=true")
    projects = listing.get("projects", []) if isinstance(listing, dict) else listing
    for p in projects if isinstance(projects, list) else []:
        if isinstance(p, dict) and p.get("name") == name:
            return str(p["id"])
    raise SystemExit(f"no project named {name!r} on the stand ({status})")


def copy_knowledge(target_id: str, source_id: str | None = None) -> dict[str, object]:
    """Export the source project's knowledge and conventions and import them into the stand project."""
    source_id = source_id or source_project()
    status, bundle = _raw("GET", f"/projects/{source_id}/export-knowledge")
    if status != 200 or not bundle:
        raise SystemExit(f"the export of the source project failed ({status}): {bundle[:300]!r}")
    status, answer = _raw("POST", f"/projects/{target_id}/import-knowledge", bundle)
    if status != 200:
        raise SystemExit(f"the import into the stand failed ({status}): {answer[:500]!r}")
    counters = json.loads(answer)
    return {"bundle_bytes": len(bundle), **counters}


def _listing(project_id: str, branch: str = "*") -> list[dict[str, object]]:
    # `branch=*` is the wide view (ADR-167): the copy's entries are read whatever branch they landed on.
    status, listing = call("GET", f"/projects/{project_id}/knowledge?limit=0&branch={branch}", timeout=300.0)
    if status != 200 or not isinstance(listing, dict):
        raise SystemExit(f"could not list the stand's knowledge ({status}): {str(listing)[:300]}")
    entries = listing.get("entries", [])
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _entry(project_id: str, fqn: str) -> dict[str, object]:
    status, entry = call("GET", f"/projects/{project_id}/knowledge/{fqn}")
    if status != 200 or not isinstance(entry, dict):
        raise SystemExit(f"could not read {fqn} ({status}): {str(entry)[:300]}")
    return entry


def _local(fqn: object) -> str:
    return str(fqn).split("::", 1)[-1]


# --- the rewind --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AuditEvent:
    """One row of state-service's `audit_log` about a knowledge entry or a convention of the source."""

    entity_type: str
    action: str
    #: The FQN without its project prefix — the same in the source and in its copies.
    local: str
    at: str
    #: The entity as it stood before this change; None for a creation.
    before: dict[str, object] | None


@dataclass(frozen=True)
class RewindPlan:
    retire_knowledge: list[str] = field(default_factory=list)
    #: local FQN → the entry as it stood at the moment.
    restore_knowledge: dict[str, dict[str, object]] = field(default_factory=dict)
    retire_conventions: list[str] = field(default_factory=list)
    #: Changed after the moment and not put back by this rewind: a convention's body, or an entry whose
    #: audit row carries no earlier version. The build stops on any.
    unrestorable: list[str] = field(default_factory=list)


def _moment(value: str) -> datetime:
    """An aware UTC moment from the spellings the audit log, the API and this module use."""
    text = value.strip().replace(" ", "T").replace("Z", "+00:00")
    if text[-3:-2] in "+-" and text[-3:].lstrip("+-").isdigit():  # "+00" → "+00:00"
        text += ":00"
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)  # noqa: UP017


def rewind_plan(events: list[AuditEvent], created: dict[str, str], at: str) -> RewindPlan:
    """What to retire and what to put back so a copy of the base reads as it stood at `at`.

    An entity's version at a moment is the `payload_before` of its FIRST change after it: every later
    change starts from that one. Created after the moment means retired — by the audit log's word or,
    for entries the log never saw born, by the source's own `created_at`.
    """
    moment = _moment(at)
    first_after: dict[tuple[str, str], AuditEvent] = {}
    born_after: set[tuple[str, str]] = set()
    for event in sorted(events, key=lambda e: _moment(e.at)):
        if _moment(event.at) < moment:
            continue
        key = (event.entity_type, event.local)
        first_after.setdefault(key, event)
        if event.action == "create":
            born_after.add(key)
    born_after |= {("knowledge", local) for local, when in created.items() if when and _moment(when) >= moment}

    plan = RewindPlan()
    for kind, local in sorted(born_after):
        (plan.retire_knowledge if kind == "knowledge" else plan.retire_conventions).append(local)
    for (kind, local), event in sorted(first_after.items()):
        if (kind, local) in born_after:
            continue
        if kind == "knowledge" and event.before:
            plan.restore_knowledge[local] = event.before
        else:
            plan.unrestorable.append(local)
    plan.unrestorable.sort()
    return plan


#: The audit log lives in state-service's database; on the dev stand it is read through the Postgres
#: container in a read-only session — the same probe `knowledge/note/33b30a26c74e4768a2c3515955b26d4f`
#: read the control's first versions with.
AUDIT_PSQL = ("docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "ai-council-postgres-1",
              "psql", "-U", "council", "-d", "ai_council", "-At", "-c")


def _audit_events(at: str) -> list[AuditEvent]:
    sql = (
        "SELECT coalesce(json_agg(json_build_object("
        "'type', entity_type, 'action', action, 'id', entity_id, "
        "'at', to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"'), "
        "'before', payload_before) ORDER BY at, id), '[]') FROM audit_log "
        f"WHERE project_id = '{source_project()}' AND entity_type IN ('knowledge', 'convention') "
        f"AND at >= '{_moment(at).isoformat()}'"
    )
    proc = subprocess.run([*AUDIT_PSQL, sql], capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise SystemExit(f"could not read the source's audit log: {proc.stderr.strip()[:500]}")
    rows = json.loads(proc.stdout.strip() or "[]")
    return [AuditEvent(entity_type=str(r["type"]), action=str(r["action"]), local=_local(r["id"]),
                       at=str(r["at"]), before=r["before"] if isinstance(r["before"], dict) else None)
            for r in rows if isinstance(r, dict)]


#: What a knowledge write accepts of an entry's past (`KnowledgeUpdate` in api-gateway).
_RESTORABLE = ("title", "content", "format", "tags", "affected_patterns")


def rewind(project_id: str, at: str) -> dict[str, object]:
    """Retire from the copy what the source gained after `at`, and put back what it changed since."""
    created = {_local(e.get("fqn")): str(e.get("created_at", "")) for e in _listing(source_project())}
    plan = rewind_plan(_audit_events(at), created, at)
    if plan.unrestorable:
        raise SystemExit(f"the rewind to {at} cannot put these back: {', '.join(plan.unrestorable)}")
    copy = {_local(e.get("fqn")) for e in _listing(project_id)}
    retired: list[str] = []
    for local in plan.retire_knowledge:
        if local not in copy:
            continue
        status, answer = call("DELETE", f"/projects/{project_id}/knowledge/{local}")
        if status not in (200, 204):
            raise SystemExit(f"could not retire {local} ({status}): {answer}")
        retired.append(local)
    restored: list[str] = []
    # Changed after the moment but absent from the copy: deleted in the source since, or anchored only on
    # a branch the export leaves out. Named in the manifest, since the rewind cannot put them back.
    not_in_copy: list[str] = []
    for local, then in sorted(plan.restore_knowledge.items()):
        if local not in copy:
            not_in_copy.append(local)
            continue
        body: dict[str, object] = {k: then[k] for k in _RESTORABLE if then.get(k) is not None}
        body["expected_content_hash"] = str(_entry(project_id, local).get("content_hash", ""))
        status, answer = call("PUT", f"/projects/{project_id}/knowledge/{local}", body)
        if status != 200:
            raise SystemExit(f"could not put {local} back as it stood ({status}): {answer}")
        restored.append(local)
    retired_conventions: list[str] = []
    for local in plan.retire_conventions:
        status, answer = call("DELETE", f"/projects/{project_id}/conventions/{local}")
        if status in (200, 204):
            retired_conventions.append(local)
        elif status != 404:
            raise SystemExit(f"could not retire {local} ({status}): {answer}")
    return {"rewound_to": at, "retired": retired, "restored": restored, "not_in_copy": not_in_copy,
            "retired_conventions": retired_conventions}


# --- building and checking ---------------------------------------------------------------------------


def manifest(root: Path, stand: Stand) -> dict[str, object]:
    path = root / stand.manifest
    if not path.exists():
        raise SystemExit(f"no {stand.manifest} under {root}: build the stand first (`stand --stand {stand.project}`)")
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def ensure(root: Path, stand: Stand, skip_analysis: bool = False) -> dict[str, object]:
    """Build the stand, or check the one that exists; the manifest lands in `<root>/<stand.manifest>`."""
    manifest_path = root / stand.manifest
    if manifest_path.exists():
        existing = manifest(root, stand)
        ensure_checkout(str(existing["snapshot"]), stand)
        if find_project(stand.project) != existing["project_id"]:
            raise SystemExit(f"the stand project named in {stand.manifest} is gone: rebuild the stand")
        return existing
    commit = commit_before(stand.at) if stand.at else snapshot()
    work = ensure_checkout(commit, stand)
    project_id = ensure_project(work, stand.project)
    job = "" if skip_analysis else analyse(project_id)
    copied = copy_knowledge(project_id)
    rewound = rewind(project_id, stand.at) if stand.at else {}
    built: dict[str, object] = {"project": stand.project, "project_id": project_id, "snapshot": commit,
                                "checkout": str(work), "analysis_job": job, "copied": copied, **rewound,
                                "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    root.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(built, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return built


def _delivered_on_read(work: Path, file: str, state_root: Path) -> str:
    """What the REAL hooks of this machine put in front of an agent that reads `file` in `work`: the
    Read's own context plus whatever the next call hands over (a wide render is queued, ADR-178)."""
    from ai_council_eval.delivery_bench.runner import CONTEXT_HOOK, DELIVERY_HOOK
    from ai_council_eval.delivery_bench.stand import _hook

    env = {**{k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")},
           "AI_COUNCIL_STATE_ROOT": str(state_root), "CLAUDE_PROJECT_DIR": str(work)}
    session = f"currency-verify-{os.urandom(6).hex()}"
    common: dict[str, object] = {"session_id": session, "cwd": str(work),
                                 "transcript_path": str(state_root / f"{session}.jsonl")}
    read = _hook(CONTEXT_HOOK, {**common, "hook_event_name": "PreToolUse", "tool_name": "Read",
                                "tool_use_id": "toolu_verify_read", "tool_input": {"file_path": str(work / file)}},
                 env, work)
    handed = _hook(DELIVERY_HOOK, {**common, "hook_event_name": "PreToolUse", "tool_name": "Read",
                                           "tool_use_id": "toolu_verify_next", "tool_input": {}}, env, work)
    return read + "\n" + handed


def _deliveries(stand: Stand) -> dict[str, str]:
    """The hooks' delivery on `CONTROL_FILE` in a copy named after the stand (arm B) and in one named
    `nocouncil-currency` (arm A), each over a fresh clone of the stand's checkout."""
    from ai_council_eval.currency_bench.runner import CONTROL_DIR

    out: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="currency-bench-verify-") as scratch:
        base = Path(scratch)
        for name, key in ((stand.project, "council"), (CONTROL_DIR, "no_council")):
            work = base / name
            _git(base, "clone", "--quiet", "--shared", str(checkout_dir(stand)), str(work))
            out[key] = _delivered_on_read(work, CONTROL_FILE, base / f"state-{key}")
    return out


def verify(root: Path, stand: Stand) -> dict[str, object]:
    """Before a model run is spent: the copy holds the base, and the hooks deliver it in the stand's copy
    and deliver nothing in a `nocouncil-currency` one. For the control, also: the code and the base are the
    incident's, and on the control's file the misleading entry arrives while the answer does not."""
    built = manifest(root, stand)
    project_id = str(built["project_id"])
    copied = built.get("copied") if isinstance(built.get("copied"), dict) else {}
    # The count the import reported when the stand was built — the live source grows after it.
    imported = int(copied.get("imported_knowledge") or 0) if isinstance(copied, dict) else 0
    copy = _listing(project_id)
    retired_list = built.get("retired")
    retired = {str(r) for r in retired_list} if isinstance(retired_list, list) else set()
    listed = {_local(e.get("fqn")) for e in copy}
    # The copy holds what a reader on the stand's branch sees of the base: every entry the source shows on
    # `BRANCH`, written before the copy was made, is listed in the copy unless the rewind retired it. The
    # import stamps each copy with its own moment, so the earliest copy dates the export. Measured
    # 2026-09-30: the export carries the base as `BRANCH` reads it — 257 entries anchored only on other
    # branches stay out, as they stay out of every hook delivery on it — and 4 entries it shows are missing
    # or hidden in the copy (three drafts whose author the import did not find, one on a merged branch).
    # They are reported; what gates a run is that no case loses its evidence.
    exported_at = min((str(e.get("created_at", "")) for e in copy), default="")
    missing = sorted(
        _local(e.get("fqn")) for e in _listing(source_project(), branch=BRANCH)
        if str(e.get("created_at", "")) < exported_at
        and _local(e.get("fqn")) not in listed and _local(e.get("fqn")) not in retired
    )
    from ai_council_eval.currency_bench.cases import CASES
    from ai_council_eval.currency_bench.runner import stand_of

    evidence = {item for case in CASES.values() if stand_of(case) is stand
                for item in case.evidence if item.startswith("knowledge/")}
    evidence_missing = sorted(evidence - listed)
    delivered = _deliveries(stand)
    out: dict[str, object] = {"stand": stand.project, "imported_entries": imported, "stand_entries": len(copy),
                              "missing_from_copy": missing, "evidence_missing": evidence_missing,
                              "council_chars": len(delivered["council"].strip()),
                              "no_council_chars": len(delivered["no_council"].strip())}
    ready = (imported > 0 and not evidence_missing and out["council_chars"] != 0 and out["no_council_chars"] == 0)
    if stand.at:
        work = checkout_dir(stand)
        committed = _moment(_git(work, "log", "-1", "--format=%cI"))
        code = (work / CONTROL_FILE).read_text(encoding="utf-8")
        answer_title = str(_entry(project_id, ANSWER_FQN).get("title", ""))
        out.update({
            "code_before_incident": committed < _moment(stand.at),
            "code_as_then": INCIDENT_CODE_PRESENT in code and INCIDENT_CODE_ABSENT not in code,
            "control_title_as_then": str(_entry(project_id, CONTROL_FQN).get("title", "")) == CONTROL_TITLE_THEN,
            "council_control_delivered": CONTROL_TITLE_PREFIX in delivered["council"],
            "council_answer_delivered": bool(answer_title) and answer_title[:60] in delivered["council"],
        })
        ready = ready and bool(out["code_before_incident"] and out["code_as_then"] and out["control_title_as_then"]
                               and out["council_control_delivered"] and not out["council_answer_delivered"])
    out["ready"] = ready
    return out
