"""Every seam of ``client_hook_event.event_type`` derives from one vocabulary (AF-26).

The persisted string had no definition, and seven places restated it — see
``ai_council_shared/hook_events.py`` for the inventory and for how each copy failed.
The fix is one member per type in `HookEvent`; these gates are what stop copy
number eight, and each is derived from the OTHER side of the seam it guards:

* the proto enum, which is what a sender picks from;
* the live source tree, which is where a restatement would appear;
* the ORM writers, because the payload guard lives on the flush path.

A gate that listed the seams it knows about would be useless: the author who adds
a seam is the author who forgets to list it.
"""

from __future__ import annotations

import ast
from pathlib import Path

from ai_council_proto.ai_council.telemetry.v1 import ClientHookEventType
from ai_council_shared.hook_events import HookEvent, HookEventOrigin

REPO_ROOT = Path(__file__).resolve().parents[3]
CHECKPOINT = REPO_ROOT / "packages/shared/src/ai_council_shared/hook_events.py"

#: Trees whose Python is production code — the only places a restated literal can
#: reach a running service. Tests are deliberately NOT scanned: a test that spells
#: the string out is the independent check that the vocabulary did not quietly
#: change under the code, which is exactly what this file cannot do from inside.
SOURCE_TREES = (REPO_ROOT / "services", REPO_ROOT / "packages")

#: (path suffix, literal) pairs where the same characters mean something else.
#: Kept as pairs rather than whole files so an exemption cannot grow silently into
#: a licence for the whole module.
#:
#: EMPTY, and that is the finding rather than an oversight. The one entry this ever
#: held was the funnel's first step, spelled `session_start` — the same characters as
#: the event type, a different concept. AF-112 closed it by RENAMING the step to
#: `sessions` instead of explaining the collision forever: a gate that matches a FORM
#: cannot distinguish a mention from a use at all, so the only durable repair is to
#: stop writing the form. Adding an entry here is legitimate, but read that first —
#: an exemption is the weaker of the two fixes and it never stops costing.
LITERAL_EXEMPTIONS: dict[tuple[str, str], str] = {}

VOCABULARY = {event.value for event in HookEvent}


def _python_files() -> list[Path]:
    out: list[Path] = []
    for tree in SOURCE_TREES:
        for path in tree.rglob("*.py"):
            parts = set(path.parts)
            if "migrations" in parts or "__pycache__" in parts:
                # A migration is frozen history. It restates the string in SQL and
                # must keep doing so: importing live code into a migration means a
                # rename rewrites what already ran.
                continue
            if path == CHECKPOINT:
                continue
            out.append(path)
    return out


def test_the_vocabulary_covers_the_proto_enum_exactly() -> None:
    """The registry is the enum a sender picks from, not a list kept beside it."""
    from_proto = {
        member
        for member in ClientHookEventType
        if member is not ClientHookEventType.UNSPECIFIED
    }
    from_vocabulary = {event.proto for event in HookEvent}

    missing = {str(member.name) for member in from_proto - from_vocabulary}
    stale = {str(member.name) for member in from_vocabulary - from_proto}

    assert not missing, (
        f"proto has event types the vocabulary does not declare: {sorted(missing)}. "
        "Until declared, they have no persisted string, no payload allowlist and no "
        "origin — so ingest refuses them."
    )
    assert not stale, f"vocabulary declares types proto does not have: {sorted(stale)}"
    assert len(from_vocabulary) == len(HookEvent), "two members share a proto value"


def test_every_type_states_who_may_produce_it() -> None:
    """Origin is not optional: the gateway's inbound map is derived from it.

    A type with no origin would either be refused for a client that legitimately
    sends it, or — far worse — accepted from one that must not.
    """
    for event in HookEvent:
        assert isinstance(event.origin, HookEventOrigin), event.name
        assert event.payload_keys == frozenset(event.payload_keys), event.name


def test_no_module_restates_a_vocabulary_string() -> None:
    """A literal equal to a persisted event type, outside the checkpoint, is copy N+1.

    Parsed rather than grepped, so prose that mentions an event type in a docstring
    or a comment is not a finding — only a string used as a value.
    """
    offenders: list[str] = []
    for path in _python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover — a broken file fails elsewhere
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if node.value not in VOCABULARY:
                continue
            if any(
                rel.endswith(suffix) and node.value == literal
                for suffix, literal in LITERAL_EXEMPTIONS
            ):
                continue
            offenders.append(f"{rel}:{node.lineno} — {node.value!r}")

    assert not offenders, (
        "these restate a vocabulary string instead of importing `HookEvent`:\n  "
        + "\n  ".join(sorted(offenders))
    )


def test_the_exemptions_still_describe_real_lines() -> None:
    """A stale exemption is a hole nobody can see. Prove each one is still needed."""
    by_suffix = {
        suffix: [
            p
            for p in _python_files()
            if p.relative_to(REPO_ROOT).as_posix().endswith(suffix)
        ]
        for suffix, _ in LITERAL_EXEMPTIONS
    }
    for (suffix, literal), reason in LITERAL_EXEMPTIONS.items():
        paths = by_suffix[suffix]
        assert paths, f"exempted file is gone: {suffix} ({reason})"
        assert any(literal in p.read_text(encoding="utf-8") for p in paths), (
            f"{suffix} no longer contains {literal!r} — drop the exemption"
        )


#: The name every writer that skips the ORM flush path must call for itself.
_EXPLICIT_GUARD = "assert_hook_payload_allowed"


def _orm_bypassing_writes(source: str) -> list[int]:
    """Line numbers where this module writes `client_hook_event` around the ORM.

    Parsed, not grepped, and derived from the SHAPES that skip `before_insert` rather
    than from a list of forbidden strings: a Core `insert()`/`pg_insert()` on the
    model, a `bulk_insert_mappings` naming it, or raw SQL naming the table. A string
    list would have to be extended by whoever adds the next bypass — which is the one
    person who will not think to.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:  # pragma: no cover — a broken file fails elsewhere
        return []

    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "insert into client_hook_event" in node.value.lower():
                lines.append(node.lineno)
            continue
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(
            func, "id", "",
        )
        if name not in {"insert", "pg_insert", "bulk_insert_mappings"}:
            continue
        if any(
            isinstance(arg, ast.Name) and arg.id == "ClientHookEvent"
            for arg in node.args
        ):
            lines.append(node.lineno)
    return lines


def test_nothing_writes_the_table_around_the_orm_unguarded() -> None:
    """A bypass is allowed only if it applies the PII rule itself (AF-115).

    ``before_insert`` fires for ``session.add(ClientHookEvent(...))`` and not for a
    Core ``insert()``. The old form of this gate banned the bypassing SHAPES outright,
    which made the limit look like a property when it was a prohibition: the first
    batch writer this table ever needs would have had to break the gate to exist, and
    the PII rule would then apply to some writers and not others — exactly the
    asymmetry AF-25 closed between ingest and the GDPR cascade.

    So the rule moved into a function anyone can call, and this asks the question that
    actually matters: does the module that bypasses the ORM check the keys itself?
    """
    offenders: list[str] = []
    for path in _python_files():
        source = path.read_text(encoding="utf-8")
        hits = _orm_bypassing_writes(source)
        if not hits or _EXPLICIT_GUARD in source:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        offenders += [f"{rel}:{line}" for line in hits]

    assert not offenders, (
        "these write client_hook_event around the ORM flush path without calling "
        f"{_EXPLICIT_GUARD}, so nothing checks what they store:\n  "
        + "\n  ".join(sorted(offenders))
    )


def test_the_bypass_detector_is_not_blind() -> None:
    """Anti-vacuum: the reader above must actually recognise a bypass.

    Without this, a refactor that broke the AST walk would leave a permanently green
    gate — the failure mode that made `test_every_tool_has_a_result_extractor` unable
    to fail at all (AF-10).
    """
    assert _orm_bypassing_writes(
        "session.execute(insert(ClientHookEvent), rows)",
    ) == [1]
    assert _orm_bypassing_writes(
        "session.bulk_insert_mappings(ClientHookEvent, rows)",
    ) == [1]
    assert _orm_bypassing_writes(
        'conn.execute(text("INSERT INTO client_hook_event (id) VALUES (1)"))',
    ) == [1]
    # And must not fire on the ORM path it is fine with, nor on prose.
    assert _orm_bypassing_writes("session.add(ClientHookEvent(session_id=x))") == []
    assert _orm_bypassing_writes('"""we never insert into ClientHookEvent"""') == []
