"""Check the Rust call resolver (`l3_metrics/_rust_names.py`, `_rust_calls.py`, ADR-158) edge by edge
against what rust-analyzer binds.

## What it can say, and what it cannot

rust-analyzer's LSIF index records, for every name it resolved, where the definition is. Each CALLS
edge is looked up among the references on its caller's file and line that carry the target's name:

    correct   one of them is defined inside the target function's lines;
    FALSE     there are such references, and none is defined there — a wrong edge;
    unseen    rust-analyzer resolved no reference of that name on that line (code under a `cfg` the
              index was not built for, a reference it could not resolve). Unseen is NOT correct: read
              those by eye.

A function declared more than once under exclusive `cfg`s (`#[cfg(loom)] fn f` / `#[cfg(not(loom))] fn f`)
is one entity of the graph — one fqn, one node holding the first declaration's lines — while
rust-analyzer binds a call to the variant its build selects; so a target counts as reached when the
definition is inside ANY declaration of its fqn. A reference whose definition is the reference itself
is a declaration (`let tempfile = tempfile();` names a binding before it calls), not a use, and is
passed over. A body under a `cfg` the index was not built for (`#[cfg(fuzzing)]`, `#[cfg(windows)]`)
is resolved by rust-analyzer without its scope and may read FALSE: read those by eye.

A planted false edge — a correct one pointed at another function of the same name — must come out
FALSE, or the instrument proves nothing; it is printed as `control`. Recall is counted over
rust-analyzer's references written as a call (`name(` or `name::<`) whose definition is a function the
analysis has a node for and which stand inside another such function: an edge, or none. rust-analyzer
resolves calls inside macro arguments too, which the analysis does not read (`_rust_calls`), so recall
counts those as missed. Positions are compared as character columns; LSIF counts UTF-16 units, which
differ only on a line with a character outside the Basic Multilingual Plane.

Run (rust-analyzer needs the workspace's `cargo metadata`, so its dependencies must be fetchable):

    RUSTUP_TOOLCHAIN=stable rust-analyzer lsif <workspace root> > index.lsif
    uv run --no-sync python scripts/dev/rust_calls_vs_lsif.py <workspace root> <index.lsif> <report.json>
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.l3_metrics.rust import _all_functions, _name_functions, _read_files
from ai_council_plugins.runner import run_analysis
from ai_council_plugins.rust_syntax import first_row

_CALL_AFTER = re.compile(r"\s*(\(|::<)")


@dataclass(frozen=True)
class Reference:
    name: str
    end: int
    defined_in: str
    defined_line: int


@dataclass(frozen=True)
class Span:
    fqn: str
    path: str
    name: str
    start: int
    end: int


def main() -> None:
    root, index, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3])
    references = read_index(index, root)
    results = run_analysis(root, "p", ["rust"], layers=["L1", "L3"])
    l3 = results["L3_metrics"]
    spans = {n.fqn: _span(n.fqn, n.properties) for n in l3.nodes if n.label == "Function"}
    variants = declarations_of(root, results["L1_structure"].metadata)
    calls = [e for e in l3.edges if e.edge_type == "CALLS"]
    edges = sorted({
        (e.source_fqn, e.target_fqn, int(e.properties["line"])) for e in calls if "candidates" not in e.properties
    })
    verdicts = {edge: judge(edge, spans, references, variants) for edge in edges}
    counts = Counter(verdicts.values())
    counts.update(judge_candidates(calls, spans, references, variants))
    control = plant(edges, spans, references, variants)
    recall = recall_of(root, references, spans, {(s, t) for s, t, _ in edges})
    report = {
        "edges": len(edges), "verdicts": dict(counts), "control": control, "recall": recall,
        "false": [_row(e, spans) for e, v in verdicts.items() if v == "FALSE"],
        "unseen": [_row(e, spans) for e, v in verdicts.items() if v == "unseen"],
    }
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in report.items() if k not in ("false", "unseen")}, ensure_ascii=False))


def declarations_of(root: Path, l1_metadata: dict) -> dict[str, list[tuple[int, int]]]:
    """fqn -> the (start, end) lines of EVERY declaration L3 names so, `cfg` variants included."""
    files = sorted(root / rel for rel in l1_metadata["file_modules"])
    context = AnalysisContext("p", root, Language.RUST, files)
    found: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for rs_file in _read_files(context, l1_metadata):
        _name_functions("p", rs_file)
        for function in _all_functions(rs_file):
            found[function.fqn].append((first_row(function.node) + 1, function.node.end_point[0] + 1))
    return found


def _span(fqn: str, properties: dict) -> Span:
    return Span(fqn, str(properties["file_path"]), str(properties["name"]),
                int(properties["start_line"]), int(properties["end_line"]))


def _row(edge: tuple[str, str, int], spans: dict[str, Span]) -> dict[str, object]:
    caller, target, line = edge
    return {"file": spans[caller].path, "line": line, "caller": caller, "target": target}


def read_index(index: Path, root: Path) -> dict[tuple[str, int], list[Reference]]:
    """(repo-relative path, 0-based line) -> the references rust-analyzer resolved there."""
    graph = _Graph()
    with index.open(encoding="utf-8") as lines:
        for line in lines:
            graph.add(json.loads(line))
    return graph.references(root)


class _Graph:
    def __init__(self) -> None:
        self.documents: dict[int, str] = {}
        self.ranges: dict[int, tuple[int, int, int]] = {}
        self.document_of: dict[int, int] = {}
        self.next: dict[int, int] = {}
        self.definition: dict[int, int] = {}
        self.items: dict[int, list[int]] = defaultdict(list)

    def add(self, entry: dict) -> None:
        label = entry.get("label")
        if label == "document":
            self.documents[entry["id"]] = unquote(urlparse(entry["uri"]).path)
        elif label == "range":
            start, end = entry["start"], entry["end"]
            self.ranges[entry["id"]] = (start["line"], start["character"], end["character"])
        elif label == "contains":
            for vertex in entry["inVs"]:
                self.document_of[vertex] = entry["outV"]
        elif label == "next":
            self.next[entry["outV"]] = entry["inV"]
        elif label == "textDocument/definition":
            self.definition[entry["outV"]] = entry["inV"]
        elif label == "item":
            self.items[entry["outV"]].extend(entry["inVs"])

    def references(self, root: Path) -> dict[tuple[str, int], list[Reference]]:
        texts: dict[str, list[str]] = {}
        found: dict[tuple[str, int], list[Reference]] = defaultdict(list)
        for range_id, (line, start, end) in self.ranges.items():
            path = self._relative(self.document_of.get(range_id), root)
            definitions = self.items.get(self.definition.get(self.next.get(range_id, -1), -1), [])
            if path is None or not definitions:
                continue
            text = texts.setdefault(path, (root / path).read_text(encoding="utf-8").splitlines())
            name = text[line][start:end] if line < len(text) else ""
            for definition in definitions:
                defined_in = self._relative(self.document_of.get(definition), root) or "<outside>"
                defined_line, defined_start, _ = self.ranges[definition]
                if (defined_in, defined_line, defined_start) == (path, line, start):
                    continue  # the reference is the declaration itself
                found[(path, line)].append(Reference(name, end, defined_in, defined_line))
        return found

    def _relative(self, document: int | None, root: Path) -> str | None:
        path = self.documents.get(document) if document is not None else None
        if path is None or not path.startswith(str(root) + "/"):
            return None
        return path[len(str(root)) + 1:]


def judge(
    edge: tuple[str, str, int], spans: dict[str, Span], references: dict, variants: dict[str, list[tuple[int, int]]],
) -> str:
    caller, target, line = edge
    callee = spans[target]
    lines = variants.get(target) or [(callee.start, callee.end)]
    named = [r for r in references.get((spans[caller].path, line - 1), []) if r.name == callee.name]
    if any(r.defined_in == callee.path and any(s - 1 <= r.defined_line <= e - 1 for s, e in lines) for r in named):
        return "correct"
    return "FALSE" if named else "unseen"


def judge_candidates(calls: list, spans: dict[str, Span], references: dict, variants: dict) -> Counter[str]:
    """A call drawn to several candidates (one of a generic trait's impls) holds rust-analyzer's target
    among them, or misses it — judged once per call, not once per candidate."""
    groups: dict[tuple[str, int], set[str]] = defaultdict(set)
    for edge in calls:
        if "candidates" in edge.properties:
            groups[(edge.source_fqn, int(edge.properties["line"]))].add(edge.target_fqn)
    verdicts: Counter[str] = Counter()
    for (caller, line), targets in groups.items():
        found = [judge((caller, t, line), spans, references, variants) for t in sorted(targets)]
        held = "candidates held" if "correct" in found else "candidates MISSED" if "FALSE" in found else "unseen"
        verdicts[held] += 1
    return verdicts


def plant(
    edges: list[tuple[str, str, int]], spans: dict[str, Span], references: dict,
    variants: dict[str, list[tuple[int, int]]],
) -> dict[str, object]:
    """A correct edge pointed at another function of its name — the instrument must call it FALSE."""
    by_name: dict[str, list[str]] = defaultdict(list)
    for span in spans.values():
        by_name[span.name].append(span.fqn)
    for caller, target, line in edges:
        others = [f for f in by_name[spans[target].name] if f != target and spans[f].path != spans[target].path]
        if others and judge((caller, target, line), spans, references, variants) == "correct":
            planted = (caller, others[0], line)
            return {"edge": _row(planted, spans), "verdict": judge(planted, spans, references, variants)}
    return {"edge": None, "verdict": "no control found"}


def recall_of(root: Path, references: dict, spans: dict[str, Span], edges: set[tuple[str, str]]) -> dict[str, int]:
    callers = defaultdict(list)
    for span in spans.values():
        callers[span.path].append(span)
    counts: Counter[str] = Counter()
    texts: dict[str, list[str]] = {}
    for (path, line), found in references.items():
        text = texts.setdefault(path, (root / path).read_text(encoding="utf-8").splitlines())
        caller = _innermost(callers.get(path, []), line + 1)
        for reference in found:
            target = _defined_function(reference, spans)
            if caller is None or target is None or not _CALL_AFTER.match(text[line][reference.end:]):
                continue
            counts["edge" if (caller.fqn, target.fqn) in edges else "no edge"] += 1
    return dict(counts)


def _innermost(candidates: list[Span], line: int) -> Span | None:
    holding = [s for s in candidates if s.start <= line <= s.end]
    return min(holding, key=lambda s: s.end - s.start) if holding else None


def _defined_function(reference: Reference, spans: dict[str, Span]) -> Span | None:
    for span in spans.values():
        if span.path == reference.defined_in and span.name == reference.name and \
                span.start - 1 <= reference.defined_line <= span.end - 1:
            return span
    return None


if __name__ == "__main__":
    main()
