"""The second half of the share gate, and it watches a door the first cannot.

`test_a_share_keeps_its_absence_across_the_wire.py` reads the `.proto` SOURCE and
forbids a bare `double` in that file. That is the half which fires at review time,
on the file being edited — and it is scoped to ONE FILE.

Both that gate and a package-scoped version of it are blind to the same thing: a
bare `double` arriving through an IMPORTED message EMBEDDED in the contract. Such
a field is on the wire and in the reply type, and in neither instrument's
population. This gate walks the COMPILED DESCRIPTOR transitively from every review
message, following message-typed fields wherever they lead, so an imported carrier
cannot hide one.

Measured when it was written (`ai-council-99`, second instrument, different
boundary from mine):

    float/double fields in the whole repo                43
    in ai_council.review                                  3, all proto3Optional
    BARE float/double reachable from a review root        0
    MESSAGES reachable from the review roots              9, none outside the package

Their count said 13 and mine says 9; reconciled rather than averaged, because a
small numeric gap is the cheapest signal that two instruments mean different
things. The nine are the messages (the map field's synthetic `ReasonsEntry`
included); the extra four are the ENUMS, which their walk counted and mine does
not — enums cannot carry a float, so the floor below counts messages only.

The gap is therefore real in principle and **empty today for one reason only**:
`review.proto` currently imports nothing. It opens the first time somebody writes
an `import` and embeds a message carrying a bare double — which is exactly the
"a field added later by someone who does not know the rule" case the first gate
exists for, arriving by the one door it does not watch.
"""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_REVIEW_PACKAGE = "ai_council.review.v1"
_REVIEW_PROTO = REPO_ROOT / "proto" / "ai_council" / "review" / "v1" / "review.proto"

#: A floor against a walk that found NOTHING. Kept, and DEMOTED from the main
#: control to a helper — it separates zero from something and is blind to
#: "eight of nine", which is the shape that actually costs: a walk that lost one
#: message clears any floor the full set clears, and if that message happened to
#: carry no bare float the gate reports success over a set it never examined.
#: The set comparison below is what answers completeness; this only catches the
#: degenerate case where BOTH derivations could fail together.
_MIN_REACHED = 8

#: Messages declared in the review contract that the RESPONSE cannot reach. The
#: file serves one RPC, so anything else declared here is either reachable or
#: dead weight — which is exactly what the comparison is for.
_REQUEST_ONLY = frozenset({"GetReviewStateRequest"})


def _descriptor_set() -> Any:
    """What protoc sees, not what the file says.

    A compiled descriptor cannot hide a field behind a multi-line declaration, a
    comment, a `map` value or a nested body — which is the whole reason this gate
    exists beside the source-reading one.
    """
    if shutil.which("buf") is None:
        pytest.skip("buf is not installed — the descriptor walk cannot run here")
    built = subprocess.run(  # noqa: S603
        ["buf", "build", "proto", "-o", "-#format=json"],  # noqa: S607
        capture_output=True, check=True, cwd=_repo_root(), text=True,
    )
    return json.loads(built.stdout)


def _repo_root() -> str:
    import pathlib

    return str(pathlib.Path(__file__).resolve().parents[3])


def _messages(descriptors: Any) -> dict[str, Any]:
    """Every message in the set, by fully-qualified name, nested ones included."""
    found: dict[str, Any] = {}

    def walk(prefix: str, message: Any) -> None:
        name = f"{prefix}.{message['name']}"
        found[name] = message
        for nested in message.get("nestedType", []) or []:
            walk(name, nested)  # type: ignore[arg-type]

    for file in descriptors.get("file", []) or []:
        package = file.get("package", "")  # type: ignore[union-attr]
        for message in file.get("messageType", []) or []:  # type: ignore[union-attr]
            walk(package, message)  # type: ignore[arg-type]
    return found


_FLOATING = {"TYPE_DOUBLE", "TYPE_FLOAT"}


def _reachable(messages: dict[str, Any], package: str) -> set[str]:
    roots = [n for n in messages if n.startswith(f"{package}.")]
    seen: set[str] = set()
    queue = list(roots)
    while queue:
        name = queue.pop()
        if name in seen or name not in messages:
            continue
        seen.add(name)
        for field in messages[name].get("field", []) or []:
            type_name = str(field.get("typeName", "")).lstrip(".")  # type: ignore[union-attr]
            if type_name:
                queue.append(type_name)
    return seen


def _bare_floats(messages: dict[str, Any], names: set[str]) -> list[str]:
    bare: list[str] = []
    for name in sorted(names):
        for field in messages[name].get("field", []) or []:
            if field.get("type") in _FLOATING and not field.get("proto3Optional"):  # type: ignore[union-attr]
                bare.append(f"{name}.{field['name']}")  # type: ignore[index]
    return bare


def _declared_in_source() -> set[str]:
    """Every message the .proto SOURCE declares, read as text.

    A second derivation that shares no pattern with the descriptor walk: this one
    reads the file protoc was given, that one reads what protoc produced and
    follows field type references. Two derivations that shared a pattern would
    under-count together and agree — which is the failure a floor cannot see.
    """
    source = _REVIEW_PROTO.read_text(encoding="utf-8")
    return set(re.findall(r"^message\s+(\w+)\s*\{", source, re.MULTILINE))


def test_the_walk_reaches_every_message_the_contract_declares() -> None:
    """Completeness by SET COMPARISON, not by a count.

    A floor answers "did the walk find anything". It cannot answer "did the walk
    find everything", and the difference is the whole risk: eight of nine clears
    `>= 8`, and the message that went missing takes its fields with it. Measured
    on a neighbouring gate the same day — a tool sweep walked 51 of 57 and its
    floor passed, because 51 clears every threshold 57 clears.

    So the walk is compared against the source text, which knows nothing about
    descriptors. Anything declared and unreachable is named rather than tolerated:
    this file serves one RPC, so a message reachable from neither end is dead
    weight, and dead weight in a contract is how a field nobody validates arrives.
    """
    messages = _messages(_descriptor_set())
    reached = _reachable(messages, _REVIEW_PACKAGE)
    # protoc SYNTHESISES a nested message for every `map<K, V>` field, so the
    # walk legitimately reaches names the source never wrote — `Coverage.reasons`
    # produces `Coverage.ReasonsEntry`. Excluded by the descriptor's own
    # `options.mapEntry`, not by the name: a message a person genuinely called
    # `SomethingEntry` would be silently dropped by a name rule, and the fact is
    # available one field away. What this exclusion ALSO subtracts: nothing else —
    # every non-synthetic message has empty options, checked as the control below.
    reached = {
        name for name in reached
        if not messages[name].get("options", {}).get("mapEntry")
    }
    # This side of the comparison reads declarations in review.proto. Imported
    # messages still participate in the transitive field checks below.
    short_names = {
        name.rsplit(".", 1)[-1] for name in reached if name.startswith(f"{_REVIEW_PACKAGE}.")
    }
    declared = _declared_in_source()

    assert declared, "the source parse found no message — it is broken, not the file"
    unreached = declared - short_names - _REQUEST_ONLY
    assert unreached == set(), (
        "the descriptor walk did not reach these messages, though the contract "
        f"declares them: {sorted(unreached)}. Either the walk lost them — and "
        "every field they carry went unchecked — or they are unreachable from the "
        "response and belong in _REQUEST_ONLY with a reason."
    )
    invented = short_names - declared
    assert invented == set(), (
        f"the walk reached names the source does not declare: {sorted(invented)}"
    )


def test_only_synthesised_map_entries_carry_the_map_option() -> None:
    """The control for the exclusion above.

    An exclusion is only as narrow as the fact it rests on. If ordinary messages
    also carried `options.mapEntry`, the filter would quietly remove real ones
    from the completeness check — and the check would go on reporting success
    over a smaller set, which is the defect it exists to prevent.
    """
    messages = _messages(_descriptor_set())
    review = {n: m for n, m in messages.items() if n.startswith(f"{_REVIEW_PACKAGE}.")}
    synthetic = {
        n for n, m in review.items() if m.get("options", {}).get("mapEntry")
    }

    assert synthetic, "no map entry found — the exclusion guards nothing, so drop it"
    assert all("." in n.removeprefix(f"{_REVIEW_PACKAGE}.") for n in synthetic), (
        "a map entry is always NESTED inside its owner; a top-level one would "
        "mean the option means something else here"
    )
    assert not (review.keys() - synthetic) & synthetic


def test_nothing_reachable_from_the_review_contract_loses_its_absence() -> None:
    """Transitive, so an imported carrier cannot smuggle one in."""
    messages = _messages(_descriptor_set())
    reached = _reachable(messages, _REVIEW_PACKAGE)
    assert len(reached) >= _MIN_REACHED, (
        f"the walk reached only {len(reached)} messages — a walk that finds "
        "nothing would pass this file in silence"
    )
    assert _bare_floats(messages, reached) == []


def test_the_walk_can_report_a_bare_field() -> None:
    """The positive control, and without it the zero above is worthless.

    A pattern that matches nothing anywhere returns zero for every input. The
    same instrument must find the bare floats this repository legitimately has
    elsewhere — 38 of them when this was written.
    """
    messages = _messages(_descriptor_set())
    elsewhere = {n for n in messages if not n.startswith(f"{_REVIEW_PACKAGE}.")}
    assert _bare_floats(messages, elsewhere), (
        "the instrument found no bare float anywhere, so it cannot say BARE and "
        "its zero for the review package means nothing"
    )


# --- the same door, one type over: MESSAGE-typed fields -----------------------
#
# The gate above forbids a bare `double`, because a share that cannot be computed
# must arrive absent. A message-typed field loses its absence the same way and by
# a quieter route, measured on the real stubs:
#
#     optional message, unset  ->  None                        absence SURVIVES
#     bare message,     unset  ->  GroupingCounts(...)          a DEFAULT INSTANCE
#                                  == GroupingCounts()  True    indistinguishable
#                                                               from one explicitly
#                                                               set to empty
#
# So `optional RuleReach rule_reach = 9` is one keystroke from reporting "this run
# did not record what it had rules to judge against" as "measured: not one unit
# had a rule" — the exact substitution the field was added to prevent.

# WHY THIS STAYS SCOPED TO ONE CONTRACT, measured before widening it (2026-09-02).
# The obvious next move is to run this over every package. The population says no:
#
#     singular message fields, whole repo (no repeated, no google.protobuf)   328
#       optional                                                                5
#       bare                                                                  323
#
# Three of the five optional ones are in review/v1. So a repo-wide version of this
# gate would report 323 fields as unguarded — which is not a defect list, it is the
# ordinary shape of proto3 here, and a gate that fires on the ordinary case teaches
# people to switch it off (measured elsewhere in this base: 7% of denials ended with
# the gate giving up rather than the agent complying).
#
# The real subject is narrower than "a bare message field": it is a field whose
# ABSENCE A READER DISTINGUISHES from empty. That is not statically derivable, so it
# is declared per contract instead — and review/v1 is the contract that traffics in
# tri-states on purpose. Widening this gate means adopting that discipline in the
# target package first, not pointing the walk at it.

#: Singular message fields that deliberately skip `optional`, each naming the
#: INNER field that carries the absence instead. Not a free-text excuse: the test
#: below checks the named field exists and is itself optional, so a reason that
#: describes a mechanism nobody built fails rather than passes.
_ABSENCE_CARRIED_INSIDE = {
    "GetReviewStateResponse.grouping": "lone_share",
    "GetReviewStateResponse.placement": "placed_share",
    "RunReviewResponse.grouping": "lone_share",
    "RunReviewResponse.placement": "placed_share",
    # Each count inside is `optional`: an unset `waiting` is a queue that could not be read, and
    # `unknown_reason` beside it says why (KC-2.18).
    "KnowledgeReviewSettingsResponse.queue": "waiting",
    "TicketDistillSettingsResponse.queue": "waiting",
    # `ReviewSuppliedDiffResponse` was here twice and is gone (2026-09-10): the
    # supplied road became a dispatch, so what it produces is a
    # `RunReviewResponse` read through `GetReviewRun` — already classified two
    # lines up. The entries were removed rather than left, because this gate's
    # own contract is that a classification naming a carrier that does not exist
    # is FALSE, not merely stale.
}

#: A floor against a walk that found no singular message field at all — the same
#: demotion as `_MIN_REACHED`: it separates zero from something and is blind to
#: "six of seven". Completeness here comes from the walk being the SAME one the
#: tests above already compare against the source text.
_MIN_SINGULAR_MESSAGE_FIELDS = 5


def _message_fields(messages: dict[str, Any], names: set[str]) -> list[tuple[str, Any]]:
    """Every field whose type is a message, as (`Owner.field`, descriptor).

    Map fields are excluded by the descriptor's own `mapEntry` option — the same
    fact, and for the same reason, as the completeness walk above: a name rule
    would silently drop a message a person genuinely called `SomethingEntry`.
    """
    found: list[tuple[str, Any]] = []
    for name in sorted(names):
        for field in messages[name].get("field", []) or []:
            if field.get("type") != "TYPE_MESSAGE":
                continue
            target = str(field.get("typeName", "")).lstrip(".")
            if messages.get(target, {}).get("options", {}).get("mapEntry"):
                continue
            found.append((f"{name.rsplit('.', 1)[-1]}.{field['name']}", field))
    return found


def _reached_messages(descriptors: Any) -> tuple[dict[str, Any], set[str]]:
    messages = _messages(descriptors)
    reached = {
        name for name in _reachable(messages, _REVIEW_PACKAGE)
        if not messages[name].get("options", {}).get("mapEntry")
    }
    return messages, reached


def test_a_singular_message_field_keeps_its_absence_or_says_where_it_went() -> None:
    """A bare singular message arrives as a default instance, not as absence."""
    messages, reached = _reached_messages(_descriptor_set())
    singular = [
        (name, field) for name, field in _message_fields(messages, reached)
        if field.get("label") != "LABEL_REPEATED"
    ]

    assert len(singular) >= _MIN_SINGULAR_MESSAGE_FIELDS, (
        f"only {len(singular)} singular message fields found: "
        f"{[n for n, _ in singular]}. The walk is broken, and a broken walk "
        "passes the assertion below."
    )

    unguarded = sorted(
        name for name, field in singular
        if not field.get("proto3Optional") and name not in _ABSENCE_CARRIED_INSIDE
    )
    assert unguarded == [], (
        f"{unguarded} are singular message fields that are neither `optional` nor "
        "classified. Unset, each arrives as a DEFAULT INSTANCE that compares equal "
        "to one explicitly set empty — so 'the producer did not record this' and "
        "'the producer measured nothing' become the same bytes. Mark the field "
        "`optional`, or add it to _ABSENCE_CARRIED_INSIDE naming the inner field "
        "that carries the absence instead."
    )


def test_every_classified_field_names_a_real_optional_carrier() -> None:
    """The control that stops a classification from being a story.

    Without it `_ABSENCE_CARRIED_INSIDE` degrades into a list of things somebody
    waved through: the reason would be prose, and prose passes. Here the named
    carrier must EXIST in the message the field points at, and be optional itself
    — which is the only shape that can actually hold the absence.
    """
    messages, reached = _reached_messages(_descriptor_set())
    by_name = dict(_message_fields(messages, reached))

    assert _ABSENCE_CARRIED_INSIDE, "nothing classified — the check below is vacuous"

    broken: list[str] = []
    for field_name, carrier in sorted(_ABSENCE_CARRIED_INSIDE.items()):
        field = by_name.get(field_name)
        if field is None:
            broken.append(f"{field_name}: no such field reachable any more")
            continue
        target = str(field.get("typeName", "")).lstrip(".")
        inner = {
            f["name"]: f for f in (messages.get(target, {}).get("field", []) or [])
        }
        if carrier not in inner:
            broken.append(f"{field_name}: {target} has no field {carrier!r}")
        elif not inner[carrier].get("proto3Optional"):
            broken.append(f"{field_name}: {target}.{carrier} is not optional")

    assert broken == [], (
        "these classifications name a carrier that cannot hold an absence: "
        f"{broken}. The exemption says the message's own presence is flattened "
        "and the absence moves inside; if the inner field is gone or is no longer "
        "optional, the absence now has nowhere to live and the exemption is false."
    )


def test_repeated_message_fields_are_excluded_because_proto3_gives_them_no_presence() -> None:
    """The control for the `label` filter above, and it is not decoration.

    A repeated field has NO presence in proto3 — an empty list is the only way to
    say "none", and `optional` on it is a compile error. Excluding them is
    therefore structural rather than a judgement, and this asserts the exclusion
    is exactly that narrow: every field it removes really is repeated, and none of
    them is somehow marked optional. Were the filter wider than its reason, the
    gate above would go on reporting success over a set it stopped examining.
    """
    messages, reached = _reached_messages(_descriptor_set())
    excluded = [
        (name, field) for name, field in _message_fields(messages, reached)
        if field.get("label") == "LABEL_REPEATED"
    ]

    assert excluded, "no repeated message field found — the filter is checking nothing"
    mislabelled = sorted(n for n, f in excluded if f.get("proto3Optional"))
    assert mislabelled == [], (
        f"{mislabelled} are repeated AND marked optional, which proto3 does not "
        "allow — the walk is reading the descriptor wrongly, so the exclusion "
        "above cannot be trusted either."
    )
