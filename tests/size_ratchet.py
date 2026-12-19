"""The size ratchet: no function, class or file past the analyzer's size limits grows, and none starts there.

What it does NOT do, first (convention "a mechanism declares its blind spot where it is read"):

- It does not shrink anything. What stood past the limits when the baseline was taken stays allowed
  at its recorded size: the debt is frozen, not paid. `--tighten` lowers recorded sizes to what the
  code measures now and drops what is back within the limits; nothing forces anyone to run it, so a
  function shortened and never tightened may grow back to its old size unnoticed.
- It measures Python and TypeScript, the two languages this repository is written in, and only the
  files git would commit (`committable`): a vendored directory a `.gitignore` keeps out is not ours.
  The analyzer is run on a copy of each source root holding only those files (`_committable_view`),
  not on the root in place: its walk reads a `.gitignore` only from where it starts, so `services/`
  analysed in place also parsed `services/diagram-validator/node_modules` — 9 317 files ignored only
  by the repository's root `.gitignore` — and the gate held 15 GB, starving whatever ran beside it in
  the release gate's four workers (2026-10-24).
- It leaves out test code (`ai_council_shared.testness.is_test_path`, the project's one rule for it:
  `*.test.tsx` beside a component as well as `tests/`), what the analyzer leaves out of its findings
  (`.smellignore`), and generated code (`[tool.ruff].extend-exclude`). The dashboard's counts
  include test files outside `tests/`; this gate does not hold them.
- A renamed function is a new one: its fingerprint covers its own first line. A function MOVED
  unchanged keeps its record — it is found again by `ast_fingerprint`. A file is found again by the
  hash of its content, so a file renamed AND edited in one change is new to the ratchet.
- A file is judged by the analyzer's `effective_loc` for the languages measured here; a file of a
  language L3 does not size (YAML, shell, SQL) is not judged at all.
- It judges size, not whether a split was a good one.
- The sizes are in the analyzer's units. If L3 changes how it counts, the recorded sizes are in the
  old unit: retake the baseline (`--init --force`) in the same change, and say so in it.
- `METRICS` restates which properties L8's size detectors read (`_detect_long_method`,
  `_detect_too_many_params`, `_detect_god_class`, `_detect_large_file`); a new size criterion there
  is not seen here until it is added, and a kind added here joins the baseline with `--init-kind`.

The sizes are the analyzer's own — L3 computes them, the same plugin the quality dashboard reads —
and L8's thresholds decide what is past the limits, so this gate and the "No long methods" / "No god
classes" checks and the `large_file` findings cannot disagree about a function or a file.

    uv run --frozen python -m tests.size_ratchet --tighten
    uv run --frozen python -m tests.size_ratchet --accept KEY --reason "why it cannot be split"
    uv run --frozen python -m tests.size_ratchet --init [--force]
    uv run --frozen python -m tests.size_ratchet --init-kind File
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from ai_council_plugins.context import NodeData
from ai_council_plugins.l8_smells.common import _build_config
from ai_council_plugins.runner import run_analysis
from ai_council_shared.file_discovery import load_smellignore_set
from ai_council_shared.testness import is_test_path

REPO = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).with_name("size_ratchet_baseline.json")
PAID_BASELINE = REPO / "ee" / BASELINE.name
LANGUAGES = ["python", "typescript"]

#: For each node label, the size properties L8 judges it by and the threshold key for each.
METRICS: dict[str, dict[str, str]] = {
    "Function": {
        "loc": "l8_long_method_loc",
        "cyclomatic_complexity": "l8_long_method_cc",
        "params_count": "l8_too_many_params",
    },
    "Class": {"loc": "l8_god_class_loc", "methods_count": "l8_god_class_methods"},
    "File": {"effective_loc": "l8_large_file_loc"},
}

Limits = Mapping[str, Mapping[str, int]]
Baseline = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Measured:
    """One function, class or file as L3 measured it."""

    key: str
    kind: str
    sizes: dict[str, int]
    fingerprint: str
    location: str


def limits() -> dict[str, dict[str, int]]:
    """L8's own thresholds, per label and size property."""
    cfg = _build_config({})
    return {kind: {m: int(cfg[k]) for m, k in props.items()} for kind, props in METRICS.items()}


def source_roots(repo: Path) -> list[str]:
    """The top-level directories git tracks, minus those the analyzer leaves out of its findings."""
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    tops = sorted({path.split("/", 1)[0] for path in listed if "/" in path})
    ignored = load_smellignore_set(repo)
    return [
        top for top in tops
        if not top.startswith(".") and not (ignored and ignored.match_file(f"{top}/_"))
    ]


def committable(repo: Path) -> set[str]:
    """The files git would commit: tracked, and new ones it does not ignore.

    The analyzer walks the disk, so without this the ratchet recorded vendored code a `.gitignore`
    keeps out (katex's scripts under a service's `node_modules`, 2026-10-21) — and a dependency bump
    would have turned it red.
    """
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True, text=True, check=True,
    ).stdout
    return set(listed.splitlines())


def generated_globs(repo: Path) -> list[str]:
    """Generated code, as the linter is told it — the one place the repository names it."""
    ruff = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]
    return list(ruff.get("extend-exclude", []))


def _measured(root: str, node: NodeData, view: Path) -> Measured | None:
    props = node.properties
    sizes = METRICS.get(node.label)
    if sizes is None:
        return None
    path = str(props.get("file_path") or props.get("path") or "")
    return Measured(
        key=f"{root}:{node.fqn.split('::', 1)[-1]}",
        kind=node.label,
        sizes={m: int(props.get(m) or 0) for m in sizes},
        fingerprint=_fingerprint(node, view / path),
        location=f"{root}/{path}:{props.get('start_line', 0)}",
    )


def _fingerprint(node: NodeData, source: Path) -> str:
    """16 hex digits that tell apart every function, class or file a repository holds.

    A function or class carries the analyzer's `ast_fingerprint`. A file has none, so the hash of its
    content stands in: a file renamed without a change keeps its record, an edited one is found by key.
    """
    if node.label != "File":
        return str(node.properties.get("ast_fingerprint") or "")[:16]
    return hashlib.sha256(source.read_bytes()).hexdigest()[:16] if source.is_file() else ""


def _committable_view(repo: Path, root: str, ours: set[str], into: Path) -> Path:
    """*root* as git would commit it, copied under *into* — the analyzer then walks only what git sees.

    Same directory name, same relative paths, so keys and locations are the ones measured in place.
    """
    prefix = f"{root}/"
    (into / root).mkdir(parents=True, exist_ok=True)
    for rel in sorted(p for p in ours if p.startswith(prefix)):
        source = repo / rel
        if source.is_file():  # an index entry deleted from the working tree is not there to measure
            target = into / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return into / root


def measure(repo: Path = REPO) -> dict[str, Measured]:
    """Every function, class and file the analyzer measures in the repository's source roots."""
    logging.getLogger("ai_council_plugins").setLevel(logging.WARNING)
    generated, ours = generated_globs(repo), committable(repo)
    found: dict[str, Measured] = {}
    with tempfile.TemporaryDirectory(prefix="size-ratchet-") as views:
        for root in source_roots(repo):
            view = _committable_view(repo, root, ours, Path(views))
            results = run_analysis(view, "size", LANGUAGES, layers=["L1", "L3"])
            nodes = results["L3_metrics"].nodes if "L3_metrics" in results else []
            for item in filter(None, (_measured(root, n, view) for n in nodes)):
                path = item.location.rsplit(":", 1)[0]
                if not is_test_path(path) and not any(fnmatch(path, g) for g in generated):
                    found[item.key] = item
    return found


def is_over(item: Measured, lim: Limits) -> bool:
    return any(size > lim[item.kind][m] for m, size in item.sizes.items())


def _record_of(item: Measured, baseline: Baseline, by_print: Mapping[str, str]) -> str | None:
    """The baseline key standing for this item: its own, or the one it moved from unchanged."""
    if item.key in baseline:
        return item.key
    return by_print.get(item.fingerprint) if item.fingerprint else None


def _fingerprints(baseline: Baseline) -> dict[str, str]:
    return {entry["fingerprint"]: key for key, entry in baseline.items() if entry.get("fingerprint")}


def judge(current: Mapping[str, Measured], baseline: Baseline, lim: Limits) -> list[str]:
    """Every function, class or file that grew past its record, or is new and past the limits."""
    by_print = _fingerprints(baseline)
    problems: list[str] = []
    for item in sorted(current.values(), key=lambda i: i.key):
        if not is_over(item, lim):
            continue
        record = _record_of(item, baseline, by_print)
        recorded = baseline[record] if record else {}
        allowed = {m: max(lim[item.kind][m], int(recorded.get(m, 0))) for m in item.sizes}
        grown = [f"{m} {item.sizes[m]} > {allowed[m]}" for m in item.sizes if item.sizes[m] > allowed[m]]
        if grown:
            what = "grew past its recorded size" if record else "is new and past the limits"
            problems.append(f"{item.location} {item.key} {what}: {', '.join(grown)}")
    return problems


def _entry(item: Measured, reason: str) -> dict[str, Any]:
    return {"kind": item.kind, **item.sizes, "fingerprint": item.fingerprint, "reason": reason}


def tighten(current: Mapping[str, Measured], baseline: Baseline, lim: Limits) -> Baseline:
    """Lower every record to what the code measures now; drop what is gone or back within limits.

    Never raises a record and never adds one: a function that grew keeps its old record and stays
    red. A record whose function moved unchanged follows it to its new key.
    """
    by_print = _fingerprints(baseline)
    tightened: Baseline = {}
    for item in current.values():
        record = _record_of(item, baseline, by_print)
        if record is None or not is_over(item, lim):
            continue
        old = baseline[record]
        lowered = {m: min(item.sizes[m], int(old.get(m, item.sizes[m]))) for m in item.sizes}
        tightened[item.key] = {**old, **lowered, "fingerprint": item.fingerprint}
    return dict(sorted(tightened.items()))


def accept(current: Mapping[str, Measured], baseline: Baseline, key: str, reason: str) -> Baseline:
    """Record one function, class or file at its current size, with the reason a reviewer will read."""
    if not reason.strip():
        raise SystemExit("--accept needs a --reason: the record is the only place the exception is explained")
    if key not in current:
        raise SystemExit(f"{key} is not measured in the repository; keys look like {next(iter(current), '?')}")
    return dict(sorted({**baseline, key: _entry(current[key], reason)}.items()))


def initial(current: Mapping[str, Measured], lim: Limits) -> Baseline:
    """Everything past the limits today, recorded at its current size."""
    reason = f"standing on {datetime.now(UTC).date().isoformat()}"
    return dict(sorted((i.key, _entry(i, reason)) for i in current.values() if is_over(i, lim)))


def initial_kind(current: Mapping[str, Measured], lim: Limits, baseline: Baseline, kind: str) -> Baseline:
    """Record every *kind* item past the limits today, beside a baseline that holds none of that kind.

    For a size the ratchet starts to judge: the records already there stay exactly as they are.
    `--init --force` would retake them all and bless every function that had grown since.
    """
    if kind not in METRICS:
        raise SystemExit(f"{kind} is not a kind the ratchet measures: {', '.join(METRICS)}")
    if any(entry.get("kind") == kind for entry in baseline.values()):
        raise SystemExit(f"the baseline already records {kind}; --tighten and --accept change those records")
    fresh = {key: entry for key, entry in initial(current, lim).items() if entry["kind"] == kind}
    return dict(sorted({**baseline, **fresh}.items()))


def _read_baseline(path: Path) -> Baseline:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def load_baseline(path: Path | None = None) -> Baseline:
    """Load both roots together so records can follow code that moves across them."""
    if path is not None:
        return _read_baseline(path)
    return dict(sorted({**_read_baseline(BASELINE), **_read_baseline(PAID_BASELINE)}.items()))


def _write_baseline(baseline: Baseline, path: Path) -> None:
    lines = [f"  {json.dumps(k)}: {json.dumps(v, sort_keys=True)}" for k, v in baseline.items()]
    path.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")


def save_baseline(baseline: Baseline, path: Path | None = None) -> None:
    """Store paid records under their own root, outside the exported tree."""
    if path is not None:
        _write_baseline(baseline, path)
        return
    open_records: Baseline = {}
    paid_records: Baseline = {}
    for key, entry in baseline.items():
        records = paid_records if key.startswith("ee:") else open_records
        records[key] = entry
    if paid_records or PAID_BASELINE.exists():
        _write_baseline(paid_records, PAID_BASELINE)
    _write_baseline(open_records, BASELINE)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("--tighten", action="store_true", help="lower records to what the code measures now")
    parser.add_argument("--accept", metavar="KEY", help="record one function, class or file at its current size")
    parser.add_argument("--reason", default="", help="why --accept is right; stored beside the record")
    parser.add_argument("--init", action="store_true", help="record everything past the limits today")
    parser.add_argument("--force", action="store_true", help="let --init replace an existing baseline")
    parser.add_argument("--init-kind", metavar="KIND", help="record one kind the baseline does not hold yet")
    args = parser.parse_args()
    current, lim, baseline = measure(), limits(), load_baseline()
    if args.init_kind:
        baseline = initial_kind(current, lim, baseline, args.init_kind)
    elif args.init:
        if baseline and not args.force:
            raise SystemExit(f"{BASELINE} exists; --init --force replaces it")
        baseline = initial(current, lim)
    elif args.accept:
        baseline = accept(current, baseline, args.accept, args.reason)
    elif args.tighten:
        baseline = tighten(current, baseline, lim)
    save_baseline(baseline)
    problems = judge(current, baseline, lim)
    print(f"{len(baseline)} records; {len(problems)} past them")
    for problem in problems:
        print(f"  {problem}")


if __name__ == "__main__":
    main()
