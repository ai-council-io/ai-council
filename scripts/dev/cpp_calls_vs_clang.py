"""Check the C++ call resolver (`l3_metrics/_cpp_names.py`, ADR-158) site by site against what clang binds.

## What it can say, and what it cannot

Every call site the resolver resolved is looked up among clang's calls (`cpp_clang_truth.py`) at the same
file, line and called name, from the same caller — or, where clang names the caller differently (a body
a macro writes: `TEST_F(A, B)` is clang's `A_B_Test::TestBody`), at the same file, line and name alone:

    correct   clang binds one of those calls to the resolver's target;
    FALSE     clang has calls there, and none to that target — a wrong edge;
    unseen    clang has no such call: its unit did not compile, the code is under an `#if` or in a template
              clang never instantiated, or a macro argument moved the call's line. Unseen is NOT correct:
              read those by eye.

Names are compared without the overload suffix (`name@hash`, `_identity`), as clang's qualified name has
none. Which overload is checked by place, where the truth records it (`callee_file`, `callee_line`, and
the first declaration): an exact edge must reach the node whose lines hold clang's callee (`overload`
right / WRONG), and a call drawn to several candidates must hold it among them (`candidates` held /
MISSED). A call of an explicit specialization is `specialization`, not judged: the analysis has one node
for a template and its specializations. A callee whose definition clang did not compile (`callee_defined`
false) is known only by its declaration, while the node is the definition: when the declaration is not
in the node's lines, the call is `not measured`, never WRONG. Two `#if` branches defining one function
are one node — the first branch's — so a call clang binds to the other branch reads WRONG, and so does a
call of one of two internal-linkage functions sharing a name (`_cpp_names`): read those by eye. A second
control — an exact edge pointed at another overload of its name — must come out WRONG.

A planted false site — a correct one pointed at another function of the same name — must come out FALSE,
or the instrument proves nothing; it is printed as `control`. Recall is counted over clang's calls whose
caller and callee both have a node: an edge, no edge (with the resolver's reason), or no site at all.

Run (after `cpp_clang_truth.py`):

    uv run --no-sync python scripts/dev/cpp_calls_vs_clang.py <project root> <truth.json> <report.json>

Measured 2026-09-24: leveldb — 3 245 resolved, 3 143 correct, 0 FALSE, 102 unseen, recall 2 658 of 3 087;
jsoncpp — 1 691 resolved, 1 597 correct, 0 FALSE, 94 unseen, recall 820 of 1 136.
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import ai_council_plugins.l3_metrics._cpp_names as cpp_names
from ai_council_plugins.l3_metrics import _calls
from ai_council_plugins.l3_metrics._identity import overload_base
from ai_council_plugins.runner import run_analysis

PROJECT = "p"


def main() -> None:
    root, truth_path, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3])
    truth = json.loads(truth_path.read_text())
    # Every target the core drew a call to: one, or each overload candidate (node identity, 2026-10-01).
    recorded: list[tuple[_calls.CallSite, _calls.Targets, str]] = []
    path_of: dict[int, str] = {}
    resolve, read_sites = cpp_names.resolve_calls, cpp_names._BodyReader.sites

    def recording(sites, index):  # noqa: ANN001, ANN202 - the resolver's own signature
        recorded.extend((site, *_calls._resolve(site, index)) for site in sites)
        return resolve(sites, index)

    def tagged(reader):  # noqa: ANN001, ANN202
        sites = read_sites(reader)
        for site in sites:
            path_of[id(site)] = reader._path
        return sites

    cpp_names.resolve_calls = recording
    setattr(cpp_names._BodyReader, "sites", tagged)  # noqa: B010 - an instrument patching the reader it measures
    l3 = run_analysis(root, PROJECT, ["cpp"], layers=["L1", "L3"])["L3_metrics"]
    nodes = {n.fqn: n for n in l3.nodes if n.label == "Function"}
    functions = set(nodes)
    named_functions = {overload_base(fqn) for fqn in functions}

    def short(fqn: str) -> str:
        return fqn.split("::", 1)[1].split("/", 1)[1]

    def named(fqn: str) -> str:
        """The qualified name clang knows: no overload suffix."""
        return overload_base(short(fqn))

    by_place: dict[tuple[str, int, str, str], set[str]] = defaultdict(set)
    by_line: dict[tuple[str, int, str], set[str]] = defaultdict(set)
    places: dict[tuple[str, int, str, str], set[tuple[str, int]]] = defaultdict(set)
    """(file, line, name, callee) -> where clang's callee is: its definition and its first declaration."""
    specializations: set[tuple[str, int, str, str]] = set()
    undefined: set[tuple[str, int, str, str]] = set()
    """Calls whose callee clang knows only by a declaration: its definition did not compile."""
    callers: dict[str, set[str]] = defaultdict(set)
    for call in truth["calls"]:
        by_place[(call["file"], call["line"], call["caller"], call["name"])].add(call["callee"])
        by_line[(call["file"], call["line"], call["name"])].add(call["callee"])
        callers[call["file"]].add(call["caller"])
        key = (call["file"], call["line"], call["name"], call["callee"])
        if call.get("callee_file") is not None and "callee_line" in call:
            places[key].add((call["callee_file"], call["callee_line"]))
        declared = call.get("callee_declared")
        if declared and declared[0] is not None:
            places[key].add((declared[0], declared[1]))
        if call.get("specialization"):
            specializations.add(key)
        if not call.get("callee_defined", True):
            undefined.add(key)

    def holds(fqn: str, place: tuple[str, int]) -> bool:
        node = nodes.get(fqn)
        if node is None:
            return False
        file, line = place
        return node.properties.get("file_path") == file and node.properties["start_line"] <= line <= (
            node.properties["end_line"]
        )

    def overload_verdict(site: _calls.CallSite, targets: tuple[str, ...]) -> str | None:
        """Whether the edge reaches the overload clang binds; None when the truth has no place for it."""
        key = (path_of[id(site)], site.line, site.name, named(targets[0]))
        if key in specializations:
            return "specialization"
        where = places.get(key)
        if not where:
            return None
        held = any(holds(target, place) for target in targets for place in where)
        if not held and key in undefined:
            return None
        if len(targets) == 1:
            return "right" if held else "WRONG"
        return "held" if held else "MISSED"

    def verdict(site: _calls.CallSite, target: str) -> str:
        file = path_of[id(site)]
        if short(site.caller) in callers[file]:
            callees = by_place.get((file, site.line, short(site.caller), site.name))
        else:
            callees = by_line.get((file, site.line, site.name))
        if not callees:
            return "unseen"
        return "correct" if named(target) in callees else "FALSE"

    resolved = [(site, target) for site, targets, _ in recorded for target in targets]
    verdicts: Counter[str] = Counter()
    false_sites, unseen = [], []
    for site, target in resolved:
        v = verdict(site, target)
        verdicts[v] += 1
        entry = (path_of[id(site)], site.line, short(site.caller), site.name, short(target))
        if v == "FALSE":
            false_sites.append(entry)
        elif v == "unseen":
            unseen.append(entry)

    overloads: Counter[str] = Counter()
    wrong_overloads: list[tuple[str, int, str, str]] = []
    for site, targets, _ in recorded:
        if targets and all(verdict(site, target) == "correct" for target in targets):
            v = overload_verdict(site, targets)
            overloads[v or "not measured"] += 1
            if v in ("WRONG", "MISSED"):
                reached = ", ".join(map(short, targets))
                wrong_overloads.append((path_of[id(site)], site.line, short(site.caller), reached))

    same_name: dict[str, list[str]] = defaultdict(list)
    for fqn in functions:
        same_name[named(fqn).rsplit(".", 1)[-1]].append(fqn)
    control = next(
        ((short(site.caller), site.line, site.name, short(other), verdict(site, other))
         for site, target in resolved if verdict(site, target) == "correct"
         for other in same_name[site.name] if named(other) != named(target)),
        None,
    )
    # An exact edge pointed at another overload of its name: right by name, and must be WRONG by place.
    overload_control = next(
        ((short(site.caller), site.line, short(other), overload_verdict(site, (other,)))
         for site, targets, _ in recorded if len(targets) == 1 and overload_verdict(site, targets) == "right"
         for other in same_name[site.name] if other != targets[0] and named(other) == named(targets[0])),
        None,
    )

    ours: dict[tuple[str, str, int, str], list[tuple[str | None, str]]] = defaultdict(list)
    for site, targets, reason in recorded:
        for target in targets or (None,):
            ours[(path_of[id(site)], named(site.caller), site.line, site.name)].append(
                (named(target) if target else None, reason),
            )
    reachable = [c for c in truth["calls"] if f"{PROJECT}::cpp_function/{c['caller']}" in named_functions
                 and f"{PROJECT}::cpp_function/{c['callee']}" in named_functions]
    recall: Counter[str] = Counter()
    missed: Counter[str] = Counter()
    for call in reachable:
        got = ours.get((call["file"], call["caller"], call["line"], call["name"]))
        if not got:
            recall["no site"] += 1
        elif any(target == call["callee"] for target, _ in got):
            recall["edge"] += 1
        elif all(target is None for target, _ in got):
            recall["no edge"] += 1
            missed[got[0][1]] += 1
        else:
            recall["other target"] += 1

    report = {
        "resolver": l3.metadata["calls"], "edges": sum(1 for e in l3.edges if e.edge_type == "CALLS"),
        "verdicts": dict(verdicts), "control": control, "false_sites": false_sites, "unseen": unseen,
        "overloads": dict(overloads), "overload_control": overload_control, "wrong_overloads": wrong_overloads,
        "clang_units": len(truth["parsed"]), "clang_calls": len(truth["calls"]), "reachable": len(reachable),
        "recall": dict(recall), "missed_by_reason": dict(missed),
    }
    out.write_text(json.dumps(report, indent=1))
    for key in ("resolver", "edges", "verdicts", "control", "overloads", "overload_control", "clang_units",
                "clang_calls", "reachable", "recall", "missed_by_reason"):
        print(f"{key:17} {report[key]}")
    print("FALSE sites:", false_sites)
    print("WRONG or MISSED overloads:", wrong_overloads)


if __name__ == "__main__":
    main()
