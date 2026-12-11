"""The byte gate measures the wire only while the wire has no codec of its own.

Two places in this repository weigh a Temporal payload with
``DataConverter.default``: `test_a_rule_body_travels_once_per_run` (the gate that
says a rule body crosses once per run rather than once per group) and
`TemporalGroupJudge._dispatch_bytes` (which names the size in the refusal a
person reads). Both rest on ONE unstated fact — that the default converter is
what actually encodes the argument of ``client.execute_workflow``.

**What this file does not do.** It does not check that the numbers are right; it
checks that the instrument is pointed at the subject. And it is an enumeration,
so it inherits that shape's blind spot: it can see a converter passed at a call
site and cannot see one installed some other way — a monkeypatched
``DataConverter.default``, an interceptor rewriting payloads, a converter set on
a client this scan does not reach. `a-runtime-default-is-part-of-the-call-and-
invisible-to-enumeration` is the rule; here the default is BENIGN (no converter
argument means no codec), which is exactly why nothing at any call site records
it and why the fact needs a test of its own.

## What goes wrong if this stops being true, and why nothing else would say so

A payload codec compresses or encrypts between the payload converter and the
wire. Add one and the two measurements above keep running, keep returning a
number, and the number stops being the number the server judges against
``limit.blobSize.error``:

* compression makes ``DataConverter.default`` report MORE than the wire carries,
  so the byte gate's control arm — "un-hoisted, this run is over the ceiling" —
  could pass on a run that would actually have been accepted, and the gate would
  be asserting the value of the hoist from a number nobody sends;
* encryption pads, so `_dispatch_bytes` would UNDERSTATE the refused message in
  the sentence a reader acts on.

Neither shows up as a failure anywhere. That is the whole reason this file
exists: a wrong instrument reads exactly like a right one.

## Seen red, 2026-09-09, one mutation per assertion

    data_converter=DataConverter.default at the review-service client
                                 -> no-converter arm RED, control green
    the scan pointed at packages/ instead of services/
                                 -> control arm RED, no-converter arm green
    dataclasses.replace(DataConverter.default, payload_codec=<codec>)
                                 -> `is None` false, i.e. the codec arm fires

The third was run against a replaced copy rather than against the shipped
library, so what it establishes is that the ASSERTION discriminates — a codec
installed for real would reach the same attribute this one reads.

## The positive control

A scan that finds nothing passes for the same reason a clean scan does. So the
enumeration asserts it found the sites it is supposed to be judging, BY NAME —
including `group_judge.py`, whose client starts the very workflow the gate
weighs. If a refactor moves that client somewhere this scan cannot see, this
file goes red rather than quietly narrowing to nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

from temporalio.converter import DataConverter

_REPO = Path(__file__).resolve().parents[3]

#: The sites that must keep the default. Named rather than merely counted: a
#: count survives a file being renamed into invisibility, a name does not.
_MUST_BE_FOUND = {
    "services/review-service/src/review_service/group_judge.py",
    "services/orchestrator/src/orchestrator_service/main.py",
}


def _temporal_construction_sites() -> dict[str, list[str]]:
    """Every ``Client.connect(...)`` / ``Worker(...)`` under ``services/``.

    Matched on the attribute or name being CALLED rather than on imports, so a
    module that aliases the import is still seen. The value is the keyword names
    passed at that site, which is what the assertions below read.
    """
    sites: dict[str, list[str]] = {}
    for path in sorted((_REPO / "services").rglob("*.py")):
        if "/tests/" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:  # pragma: no cover - a broken file is another test's
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = (
                f"{func.value.id}.{func.attr}"
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                else func.id if isinstance(func, ast.Name)
                else ""
            )
            if called not in {"Client.connect", "Worker"}:
                continue
            rel = str(path.relative_to(_REPO))
            keywords = [kw.arg or "**kwargs" for kw in node.keywords]
            sites.setdefault(f"{rel}:{node.lineno}:{called}", []).extend(keywords)
    return sites


def test_the_scan_reaches_the_clients_it_judges() -> None:
    """The control: a scan that found nothing would pass every assertion below."""
    sites = _temporal_construction_sites()
    assert sites, "the scan found no Temporal client or worker at all"

    found_files = {key.split(":", 1)[0] for key in sites}
    missing = _MUST_BE_FOUND - found_files
    assert not missing, (
        f"the scan no longer reaches {sorted(missing)}, so its green says "
        f"nothing about them; it found {sorted(found_files)}"
    )


def test_no_temporal_client_or_worker_installs_its_own_converter() -> None:
    """A converter at any of these sites unpins both byte measurements at once."""
    offenders = {
        site: kwargs
        for site, kwargs in _temporal_construction_sites().items()
        if "data_converter" in kwargs or "**kwargs" in kwargs
    }
    assert not offenders, (
        f"{sorted(offenders)} passes a data converter (or forwards **kwargs that "
        f"could carry one). Two measurements encode with `DataConverter.default` "
        f"and would now be weighing their own encoding rather than the wire: the "
        f"gate in tests/unit/test_shared/test_a_rule_body_travels_once_per_run.py "
        f"and TemporalGroupJudge._dispatch_bytes, whose number reaches a person "
        f"in a refusal. Point both at the converter this site installs, or drop "
        f"the argument."
    )


def test_the_default_converter_carries_no_payload_codec() -> None:
    """The other half: the default itself could grow one in a library upgrade.

    ``payload_codec`` is the hop between the encoded payload and the bytes the
    server counts. While it is ``None``, what ``encode`` returns IS what crosses.
    """
    assert DataConverter.default.payload_codec is None, (
        f"DataConverter.default now carries "
        f"{DataConverter.default.payload_codec!r}, so encode() no longer returns "
        f"the bytes Temporal weighs against limit.blobSize.error. Both byte "
        f"measurements must run the codec too before their numbers mean anything."
    )
