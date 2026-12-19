"""Compare review quotes with the files covered by their checks on the local stand.

Run from the checkout with `uv run --frozen python scripts/internal/kr13_probe.py
--from 2026-10-22T15:06:36 --line-suffix /stable`. Historical Python identities
need the checked commit in local Git. Rows with unplaced identities are counted
separately because they cannot establish whether a quote was covered.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from ai_council_shared.knowledge_review import PLACED_SOURCES, code_ref_path, ground_place
from neo4j import READ_ACCESS, GraphDatabase, Query, Session

ROOT = Path(__file__).resolve().parents[2]
REPO = "ai-council"
LOOKUP_BATCH = 1000
REQUESTS = """
MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'answered'})
WHERE coalesce(r.task, 'code') = 'code' AND r.answered_at >= $since
  AND r.answered_at < $to AND r.line_fqn ENDS WITH $suffix
RETURN r.fqn AS fqn, r.answer AS answer, r.checked_fingerprints AS checked,
       r.grounds_unanchored AS unanchored, r.checked_on_line AS on_line,
       r.checked_sha AS sha, r.entry_fqn AS entry, r.line_fqn AS line, r.answered_at AS answered
"""
MEASURED = """
MATCH (d:ClaimDelta {project_id: $pid, tier: 'measured'})
WHERE d.applied_at > $since AND d.line_fqn ENDS WITH $suffix
  AND coalesce(d.undone_at, '') = ''
RETURN d.entry_fqn AS entry, d.line_fqn AS line, d.applied_at AS applied, d.after AS after
"""
FILES_OF = """
MATCH (n:Function) WHERE n.fqn IN $fqns RETURN n.fqn AS fqn, n.file_path AS file_path
UNION
MATCH (n:Class) WHERE n.fqn IN $fqns RETURN n.fqn AS fqn, n.file_path AS file_path
"""

UNPLACED = "identity unplaced"
OFF_COMMIT = "off commit, not completed"
BEFORE = ("inside", "partly outside", "wholly outside")
AFTER = ("inside", "outside, counted", "outside, NOT counted")


@dataclass(frozen=True)
class Check:
    identities: frozenset[str]
    sha: str


@lru_cache(maxsize=8)
def python_modules_at(root: Path, sha: str) -> dict[str, str | None]:
    if not re.fullmatch(r"[a-f0-9]{7,64}", sha):
        return {}
    tree = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "-z", sha],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if tree.returncode:
        return {}
    modules: dict[str, str | None] = {}
    for path in tree.stdout.split("\0"):
        if path.endswith(".py"):
            module = path.removesuffix(".py").replace("/", ".")
            modules[module] = None if module in modules else path
    return modules


def historical_python_path(root: Path, sha: str, identity: str) -> str | None:
    kind, _, qualified = identity.partition("/")
    if kind not in {"python_function", "python_class"}:
        return None
    repo, _, qualified = qualified.partition(".")
    if repo != REPO:
        return None
    modules = python_modules_at(root, sha)
    module, _, _ = qualified.rpartition(".")
    # A method FQN has a class component between the module and function name.
    candidates = (module, module.rpartition(".")[0]) if kind == "python_function" else (module,)
    matches = [modules[name] for name in candidates if name in modules]
    return matches[0] if len(matches) == 1 else None


def checked_files(
    check: Check,
    files: dict[str, str],
    root: Path,
) -> tuple[set[str], set[str], set[str]]:
    held: set[str] = set()
    missing: set[str] = set()
    unresolved: set[str] = set()
    for identity in check.identities:
        if identity.startswith("file/"):
            path = identity.removeprefix("file/").removeprefix(f"{REPO}/")
        else:
            path = files.get(identity)
        if path:
            held.add(path)
            continue
        missing.add(identity)
        recovered = historical_python_path(root, check.sha, identity)
        if recovered:
            held.add(recovered)
        else:
            unresolved.add(identity)
    return held, missing, unresolved


def recorded_check(row: dict[str, Any]) -> Check:
    return Check(frozenset(json.loads(row["checked"] or "{}")), row["sha"] or "")


def latest_deltas(deltas: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for delta in deltas:
        key = (delta["entry"], delta["line"])
        if key not in latest or delta["applied"] > latest[key]["applied"]:
            latest[key] = delta
    return latest


def effective_check(row: dict[str, Any], delta: dict[str, Any] | None) -> Check | None:
    if str(row["on_line"]).lower() != "false":
        return recorded_check(row)
    if delta is None or delta["applied"] <= row["answered"]:
        return None
    state = json.loads(delta["after"])
    return Check(
        frozenset(json.loads(state.get("verified_fingerprints") or "{}")),
        state.get("verified_commit") or "",
    )


def read(args: argparse.Namespace) -> tuple[list[tuple[dict[str, Any], Check | None]], dict[str, str]]:
    auth = subprocess.check_output(
        ["docker", "exec", "ai-council-neo4j-1", "printenv", "NEO4J_AUTH"],
        text=True,
        timeout=10,
    ).strip()
    user, _, password = auth.partition("/")
    with (
        GraphDatabase.driver("bolt://localhost:7687", auth=(user, password)) as driver,
        driver.session(default_access_mode=READ_ACCESS) as session,
    ):
        params = {"pid": args.project, "since": args.since, "suffix": args.line_suffix}
        rows = session.run(Query(REQUESTS, timeout=30), **params, to=args.to).data()
        latest = latest_deltas(session.run(Query(MEASURED, timeout=30), **params).data())
        checks = [(row, effective_check(row, latest.get((row["entry"], row["line"])))) for row in rows]
        identities = {
            identity
            for row, check in checks
            for candidate in (recorded_check(row), check)
            if candidate
            for identity in candidate.identities
            if not identity.startswith("file/")
        }
        return checks, graph_files(session, identities, args.project)


def graph_files(session: Session, identities: set[str], project: str) -> dict[str, str]:
    files = {}
    ordered = sorted(identities)
    for start in range(0, len(ordered), LOOKUP_BATCH):
        batch = ordered[start : start + LOOKUP_BATCH]
        rows = session.run(Query(FILES_OF, timeout=30), fqns=[f"{project}::{i}" for i in batch])
        for row in rows:
            if row["file_path"]:
                identity = row["fqn"].split("::", 1)[1]
                _, _, path = row["file_path"].partition("/")
                files[identity] = path
    return files


def before_bucket(quoted: set[str], held: set[str], unresolved: set[str]) -> str:
    if not quoted:
        return "no code ground"
    if unresolved:
        return UNPLACED
    if quoted <= held:
        return "inside"
    return "partly outside" if quoted & held else "wholly outside"


def after_bucket(places: list[str], held: set[str], unresolved: set[str], unanchored: int) -> str:
    if unresolved:
        return UNPLACED
    outside = sum(path not in held for path in places)
    if not outside:
        return "inside"
    return "outside, counted" if outside <= unanchored else "outside, NOT counted"


def _placeable_grounds(answer: str | None) -> list[dict[str, Any]]:
    return [
        ground
        for ground in json.loads(answer or "{}").get("grounds") or []
        if isinstance(ground, dict) and ground.get("source") in PLACED_SOURCES
    ]


@dataclass
class Counts:
    before: Counter[str] = field(default_factory=Counter)
    after: Counter[str] = field(default_factory=Counter)
    lined: Counter[str] = field(default_factory=Counter)
    missing: set[str] = field(default_factory=set)
    missing_rows: int = 0
    unanchored: int = 0
    exceptions: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def add(
        self,
        row: dict[str, Any],
        check: Check | None,
        files: dict[str, str],
        root: Path,
    ) -> None:
        grounds = _placeable_grounds(row["answer"])
        quoted = {code_ref_path(str(g.get("ref") or "")) for g in grounds if g["source"] == "code"} - {""}
        places = [place[0] for ground in grounds if (place := ground_place(ground))]
        self.lined["placed"] += len(places)
        self.lined["not placed"] += len(grounds) - len(places)
        unanchored = int(row["unanchored"] or 0)
        self.unanchored += unanchored
        before_held, missing, before_unresolved = checked_files(recorded_check(row), files, root)
        self.before[before_bucket(quoted, before_held, before_unresolved)] += 1
        if places:
            if check is None:
                bucket = OFF_COMMIT
            else:
                held, after_missing, unresolved = checked_files(check, files, root)
                missing.update(after_missing)
                bucket = after_bucket(places, held, unresolved, unanchored)
            self.after[bucket] += 1
            if bucket in (UNPLACED, "outside, NOT counted"):
                self.exceptions[bucket].append(row["fqn"])
        self.missing.update(missing)
        self.missing_rows += bool(missing)


def rate(numerator: int, denominator: int) -> str:
    return f"{100 * numerator / denominator:.1f} %" if denominator else "—"


def report(counts: Counts) -> None:
    judged_before = sum(counts.before[key] for key in BEFORE)
    print(f"answered code tasks: {counts.before.total()}")
    print(f"answers with a code ground and a measurable file check: {judged_before}")
    for key in BEFORE:
        print(f"  {key:24} {counts.before[key]:5}  {rate(counts.before[key], judged_before)}")
    for key in ("no code ground", UNPLACED):
        print(f"  {key:24} {counts.before[key]:5}")
    judged_after = sum(counts.after[key] for key in AFTER)
    print(f"after (KR-13): answers with a placed quote: {counts.after.total()}; judged: {judged_after}")
    for key in AFTER:
        print(f"  {key:24} {counts.after[key]:5}  {rate(counts.after[key], judged_after)}")
    for key in (OFF_COMMIT, UNPLACED):
        print(f"  {key:24} {counts.after[key]:5}")
    placed = counts.lined["placed"]
    total = counts.lined.total()
    print(f"code/diff grounds placed: {placed} of {total} ({rate(placed, total)})")
    print(f"grounds_unanchored total: {counts.unanchored}")
    print(f"identities with no file in today's base graph: {len(counts.missing)}; rows: {counts.missing_rows}")
    for bucket, fqns in counts.exceptions.items():
        for fqn in sorted(fqns):
            print(f"{bucket}: {fqn}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Project UUID to read from the graph")
    parser.add_argument("--from", dest="since", required=True)
    parser.add_argument("--to", default="9999")
    parser.add_argument("--line-suffix", default="")
    args = parser.parse_args()
    checks, files = read(args)
    counts = Counts()
    for row, check in checks:
        counts.add(row, check, files, ROOT)
    report(counts)


if __name__ == "__main__":
    main()
