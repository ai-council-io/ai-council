"""A series of variant A beside a series of variant B, task by task — the numbers the measurement's article is
written from (plan `knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`).

What it does not do: judge the solutions. The places list (layer 2), the review (layer 3) and whether a dearer
solution is the more mature one are read by people and reviewers off the diffs; this carries what the runner
recorded and nothing it would have to guess. It re-measures nothing: the spend is each task's `run.json`
(`modelUsage`, every agent, every call), the tests are `series evaluate`'s reading, Council's traces and the
transcript reconciliation are `series reconcile`'s. The size of a change is its clean lines by kind of file
(`clean_lines`), for each variant and for the kit's reference solution — how big the task is, apart from either
agent. What a series has not recorded is named — "not evaluated", "not reconciled", "no reference in the kit" —
never read as zero.

    python -m ai_council_eval.dev_bench series compare --a A-… --b B-… [--root R]

writes `compare-<a>-<b>.json` beside the two series and prints it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from ai_council_shared.git_branches.diff_text import unquote_patch_path, walk_diff

from ai_council_eval.dev_bench.evaluation import SUITES
from ai_council_eval.dev_bench.series import changed_files, load_series

SPEND_KEYS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_input_tokens",
              "cache_creation_input_tokens", "cache_creation_5m_input_tokens", "cache_creation_1h_input_tokens")


class CompareRefusedError(Exception):
    """The two series cannot be compared as A and B."""


def _json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _spend(record: dict[str, Any]) -> dict[str, Any]:
    total = (record.get("spend") or {}).get("total") or {}
    return {key: total[key] for key in SPEND_KEYS if key in total}


def _ratio(a: dict[str, Any], b: dict[str, Any]) -> dict[str, float | None]:
    return {key: round(b[key] / a[key], 2) if a.get(key) else None for key in SPEND_KEYS if key in a or key in b}


def _minutes(call: dict[str, Any]) -> float:
    if not (call.get("started") and call.get("ended")):
        return 0.0
    return (datetime.fromisoformat(call["ended"]) - datetime.fromisoformat(call["started"])).total_seconds() / 60


def _work(record: dict[str, Any]) -> dict[str, Any]:
    calls = [c for c in record.get("calls") or [] if not c.get("pending")]
    return {"calls": len(calls), "reworks": sum(c.get("kind") == "rework" for c in calls),
            "turns": sum(c.get("num_turns") or 0 for c in calls),
            "tool_uses": sum(c.get("tool_uses") or 0 for c in calls),
            "minutes": round(sum(_minutes(c) for c in calls), 1)}


def _lines(patch: str) -> dict[str, int]:
    marks = [mark for _, mark, _ in _changed_lines(patch)]
    return {"added": marks.count("+"), "removed": marks.count("-")}


def _changed_lines(patch: str) -> Iterator[tuple[str, str, str]]:
    """Every added and removed line of a unified diff as (path, `+` or `-`, text).

    Where a hunk ends is `walk_diff`'s answer, the one every reader of the format in this repository shares: the
    counts in its `@@ -l,s +l,s @@` header. So neither a trailer after the last hunk (`git format-patch` signs off
    with `-- `) nor the next file's headers are read as changed lines, with or without a `diff` line between the
    files, and a changed line that starts with `--` or `++` is a line, not a header. The path is this module's half
    (`_header_path`): `walk_diff` leaves the strip level to its caller.

    What it cannot see: lines a hand-edited hunk holds beyond what its header says are dropped (such a patch does
    not apply either).
    """
    path = ""
    for kind, line in walk_diff(patch):
        if kind == "line" and line[:1] in ("+", "-"):
            yield path, line[0], line[1:]
        elif kind == "file" and line.startswith(("--- ", "+++ ")):
            path = _header_path(line) or path


#: The kinds a changed file counts for: production code, tests, documentation, and the rest (labels,
#: configuration, build files).
KINDS = ("code", "tests", "docs", "other")
_CODE_SUFFIXES = (".java", ".kt", ".groovy", ".scala", ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".ftl", ".sql")
_C_COMMENTS = ("//", "/*", "*", "*/")
_COMMENTS = {".py": ("#",), ".sh": ("#",), ".yaml": ("#",), ".yml": ("#",), ".properties": ("#", "!"),
             ".sql": ("--",), ".xml": ("<!--",), ".html": ("<!--",)}
_TEST_NAME = re.compile(r"(Test|Tests|IT)\.\w+$|\.(test|spec)\.[jt]sx?$")


def _kind(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "/src/test/" in path or path.startswith(("tests/", "testsuite/")) or _TEST_NAME.search(name):
        return "tests"
    if path.startswith("docs/") or name.endswith((".adoc", ".md")):
        return "docs"
    return "code" if name.endswith(_CODE_SUFFIXES) else "other"


def _carries_something(text: str, path: str) -> bool:
    stripped = text.strip()
    suffix = "." + path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    starts = _COMMENTS.get(suffix, _C_COMMENTS if path.endswith(_CODE_SUFFIXES) else ())
    return bool(stripped) and not stripped.startswith(starts)


def clean_lines(patch: str) -> dict[str, dict[str, int]]:
    """Added and removed lines of a unified diff by the kind of file they are in, leaving out blank lines and lines
    that are only a comment.

    The lines are those `_changed_lines` reads off the hunks.

    What it cannot see: a comment AFTER code on the same line counts as code, a line inside a block comment that
    does not start with `*` counts as code, and a C-like line that starts with `*` (a continued multiplication)
    is read as a comment. The kind is decided by the path alone (`_kind`), so a test helper under `src/main`
    counts as code.
    """
    out = {kind: {"added": 0, "removed": 0} for kind in KINDS}
    for path, mark, text in _changed_lines(patch):
        if _carries_something(text, path):
            out[_kind(path)]["added" if mark == "+" else "removed"] += 1
    return out


def _header_path(line: str) -> str:
    """The repository path of a `--- ` or `+++ ` header, read as `-p1`: any timestamp cut, then git's C-quoting of a
    non-ASCII name undone (`unquote_patch_path`, in that order, for the reason `_diff_side_path` gives), then the
    first component dropped whatever it is (`a/`, `b/`, `before/`, `after/`); empty for `/dev/null`, whose other
    header names the file. Every patch this module reads is `-p1`: the agents' `git diff` and the kits'
    `diff -ruN before after`."""
    raw = unquote_patch_path(line[4:].split("\t", 1)[0].strip())
    if raw == "/dev/null":
        return ""
    return raw.split("/", 1)[1] if "/" in raw else raw


def _reference(series: dict[str, Any], ticket: str) -> dict[str, dict[str, int]] | str:
    """The size of the kit's reference solution of the task: how big the task is, apart from either agent."""
    if not series.get("kit"):
        return "no kit recorded"
    patch = Path(series["kit"]) / "hidden" / ticket / "reference.patch"
    return clean_lines(patch.read_text(encoding="utf-8")) if patch.is_file() else "no reference in the kit"


def _changes(task_a: Path, task_b: Path, reference: dict[str, dict[str, int]] | str) -> dict[str, Any]:
    patches = {side: (d / "diff.patch").read_text(encoding="utf-8") if (d / "diff.patch").is_file() else ""
               for side, d in (("a", task_a), ("b", task_b))}
    files = {side: set(changed_files(patch)) for side, patch in patches.items()}
    return {"both": sorted(files["a"] & files["b"]), "only_a": sorted(files["a"] - files["b"]),
            "only_b": sorted(files["b"] - files["a"]), "lines": {s: _lines(p) for s, p in patches.items()},
            "size": {"a": clean_lines(patches["a"]), "b": clean_lines(patches["b"]), "reference": reference}}


def _suite(reading: dict[str, Any] | None, suite: str) -> dict[str, Any] | str:
    if reading is None:
        return "not evaluated"
    ran = reading.get(suite) or {}
    if ran.get("outcome") != "ran":
        return str(ran.get("outcome") or "not run")
    if suite == "own":  # the task's tests on the base's code: red there means the test tests the change
        return {"outcome": "ran", "of": ran.get("tests"),
                "red_on_base": len(ran.get("failed") or []) + len(ran.get("errored") or []),
                "green_on_base": len(ran.get("passed") or [])}
    return {"outcome": "ran", "passed": len(ran.get("passed") or []), "of": ran.get("tests"),
            **({"failed": ran["failed"]} if suite == "regression" else {})}


def _tests(eval_a: dict[str, Any] | None, eval_b: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for suite in SUITES:
        out[suite] = {"a": _suite(eval_a, suite), "b": _suite(eval_b, suite)}
        if eval_a and eval_b:
            passed = {s: set((r.get(suite) or {}).get("passed") or []) for s, r in (("a", eval_a), ("b", eval_b))}
            out[suite] |= {"only_a_passed": sorted(passed["a"] - passed["b"]),
                           "only_b_passed": sorted(passed["b"] - passed["a"])}
    if eval_a or eval_b:
        out["build"] = {side: (r or {}).get("build") for side, r in (("a", eval_a), ("b", eval_b))}
    return out


def _council(task_dir: Path) -> dict[str, Any] | str:
    reading = _json(task_dir / "reconcile.json")
    if reading is None:
        return "not reconciled"
    traces = reading.get("traces")
    return {"traces": traces, "difference": reading.get("difference")} if not isinstance(traces, dict) else {
        **traces, "difference": reading.get("difference")}


def _task(ticket: str, dir_a: Path, dir_b: Path, reference: dict[str, dict[str, int]] | str) -> dict[str, Any] | str:
    task_a, task_b = dir_a / ticket, dir_b / ticket
    run_a, run_b = _json(task_a / "run.json"), _json(task_b / "run.json")
    if run_a is None or run_b is None:
        return f"not run in {'A' if run_a is None else 'B'}"
    spend_a, spend_b = _spend(run_a), _spend(run_b)
    return {"accepted": {"a": (run_a.get("accepted") or {}).get("commit"),
                         "b": (run_b.get("accepted") or {}).get("commit")},
            "spend": {"a": spend_a, "b": spend_b, "b_over_a": _ratio(spend_a, spend_b)},
            "work": {"a": _work(run_a), "b": _work(run_b)},
            "changes": _changes(task_a, task_b, reference),
            "tests": _tests(_json(task_a / "evaluation.json"), _json(task_b / "evaluation.json")),
            "council": {"a": _council(task_a), "b": _council(task_b)}}


def _setting(series: dict[str, Any]) -> dict[str, Any]:
    copy = series.get("copy") or {}
    graph = ((copy.get("digest") or {}).get("graph") or {}).get("digest")
    return {"id": series["id"], "snapshot": series.get("snapshot"), "model": series.get("model"),
            "effort": series.get("effort"), "client": series.get("claude_version"),
            "copy_graph_digest": graph, "council": (series.get("b") or {}).get("council_commit")}


def compare_series(dir_a: Path, dir_b: Path) -> dict[str, Any]:
    """Every task the two series share, side by side."""
    a, b = load_series(dir_a), load_series(dir_b)
    if (a.get("variant"), b.get("variant")) != ("a", "b"):
        msg = (f"compare takes a series of variant a and a series of variant b; got {a.get('variant')!r} and "
               f"{b.get('variant')!r}")
        raise CompareRefusedError(msg)
    tickets = [t for t in a["tasks"] if t in b["tasks"]]
    return {"a": _setting(a), "b": _setting(b),
            "tasks": {t: _task(t, dir_a, dir_b, _reference(a, t)) for t in tickets}}


def write_comparison(dir_a: Path, dir_b: Path) -> dict[str, Any]:
    """The comparison, written beside the two series as `compare-<a>-<b>.json`."""
    out = compare_series(dir_a, dir_b)
    target = dir_a.parent / f"compare-{dir_a.name}-{dir_b.name}.json"
    target.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out
