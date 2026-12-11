"""The hooks and the gateway must name the same events (AF-25, seam five).

`agent-telemetry.sh` wrote five event-type strings in bash (since HK-3.1 the hook program's
`agent-telemetry` writes them in Rust), and the gateway's inbound map listed the same five by
hand. Nothing connected them: they agreed by coincidence, and each direction of a divergence is a
real failure —

* a name the hook sends that the gateway does not accept → every such event gets a
  400 and disappears, silently, because the hook is fire-and-forget by design;
* a name the gateway accepts that no client sends → either a dead entry, or a
  SERVER-only type opened to clients, which is how a caller would forge a GDPR
  audit row or inflate the delivery aggregate.

Neither bash nor the hook program can import the vocabulary, so the seam cannot be removed — only
gated. The gate reads the SCRIPTS and the program's hooks (the producing side) and compares them
with the origin declared in the vocabulary (the accepting side).

Plural, and derived from the tree rather than listed here. Until 2026-09-08 this
read one file, because one file was all there was; the second emitter arrived as a
Python renderer and the gate said the gateway accepted a name no client sent —
correctly, and for a reason that would have been fixed by adding a path to a list.
A list of emitters is a hand-maintained registry with the failure mode
`correctness-must-not-depend-on-a-hand-maintained-registry` names: the author who
adds emitter three is the author who does not open this file. So the scan walks
`scripts/hooks/` and reads whatever is there, in any language, and the anchor that
keeps it from passing vacuously is a positive control (below) rather than a roster.
"""

from __future__ import annotations

import ast
import re
import tempfile
from pathlib import Path

from ai_council_proto.ai_council.telemetry.v1 import ClientHookEventType
from ai_council_shared.hook_events import (
    HookEvent,
    HookEventOrigin,
    client_postable_event_types,
)

from tests.unit.test_hooks.test_agent_telemetry_hook import _run

REPO_ROOT = Path(__file__).resolve().parents[3]
HOOKS_ROOT = REPO_ROOT / "scripts/hooks"
#: The hooks of the hook program (council-hooks), one module each.
PROGRAM_HOOKS = REPO_ROOT / "council-hooks/src/hooks"
HOOK_SCRIPT = PROGRAM_HOOKS / "agent_telemetry.rs"

#: The server half of the hooks (HK-1.2): mcp-server renders what a hook used to render on the
#: developer's machine, and for the render report it composes the WHOLE body the hook later
#: posts byte for byte (the program's `knowledge-render-report` "moves bytes", it builds nothing). So an
#: event type named in a body composed here is sent by a client exactly as if a script under
#: `scripts/hooks/` had spelled it. It names its types through `HookEvent`, never as a literal
#: (`test_vocabulary_is_derived.py`), so it is read from the AST rather than by the regexes below.
HOOK_SERVER_HALF = REPO_ROOT / "services/mcp-server/src/mcp_server/hook_delivery"

#: `EVENT_TYPE="file_read"` in bash. Deliberately not anchored to the start of a line or to one
#: language: the point of the constant is that the name appears once, and where it appears is
#: the emitter's business.
_ASSIGNMENT = re.compile(r'EVENT_TYPE\s*=\s*"([a-z_]*)"')
#: The same name inlined into the body a hook posts, for an emitter that does not bother
#: with a constant.
_IN_BODY = re.compile(r'"event_type"\s*:\s*\\?"([a-z_]+)\\?"')

#: `event_type: "file_read"` in Rust (`council_hooks::hooks::agent_telemetry::Own`), or a hook's own
#: constant `EVENT_TYPE: &str = "knowledge_recalled"` (`hooks::recall_trigger_ask`).
_IN_RUST = re.compile(r'\bevent_type:\s*"([a-z_]+)"|\bEVENT_TYPE:\s*&str\s*=\s*"([a-z_]+)"')

#: What a hook is written in. A file with neither suffix cannot post a body.
_EMITTER_SUFFIXES = {".sh", ".py"}


def _emitters() -> dict[Path, set[str]]:
    """Every file under `scripts/hooks/` that names an event type, and which ones."""
    found: dict[Path, set[str]] = {}
    for path in sorted(HOOKS_ROOT.rglob("*")):
        if not path.is_file() or path.suffix not in _EMITTER_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        names = {n for n in _ASSIGNMENT.findall(text) if n}
        names |= {n for n in _IN_BODY.findall(text) if n}
        if names:
            found[path] = names
    for path in sorted(PROGRAM_HOOKS.glob("*.rs")):
        names = {a or b for a, b in _IN_RUST.findall(path.read_text(encoding="utf-8"))}
        if names:
            found[path] = names
    return found


def _hook_event_value(node: ast.expr, constants: dict[str, str]) -> str | None:
    """`HookEvent.X.value` (or a module constant bound to it) as the persisted string."""
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if (
        isinstance(node, ast.Attribute) and node.attr == "value"
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name) and node.value.value.id == "HookEvent"
    ):
        return HookEvent[node.value.attr].value
    return None


def _bodies_composed_for_the_hooks() -> dict[Path, set[str]]:
    """Every module of the hooks' server half that composes a body with an `event_type`, and which."""
    found: dict[Path, set[str]] = {}
    for path in sorted(HOOK_SERVER_HALF.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants: dict[str, str] = {}
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                value = _hook_event_value(stmt.value, {})
                if value:
                    constants[stmt.targets[0].id] = value
        names = {
            value
            for node in ast.walk(tree) if isinstance(node, ast.Dict)
            for key, item in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Constant) and key.value == "event_type"
            and (value := _hook_event_value(item, constants))
        }
        if names:
            found[path] = names
    return found


def _names_the_hook_can_emit() -> set[str]:
    emitters = {**_emitters(), **_bodies_composed_for_the_hooks()}
    # The positive control: a row whose answer is known before the run. The telemetry hook
    # has emitted five names since AF-25, so a scan that cannot find it has drifted from the
    # tree and every assertion below would pass by finding nothing rather than by agreeing.
    assert HOOK_SCRIPT in emitters, (
        f"the scan found {sorted(p.name for p in emitters)} and not {HOOK_SCRIPT.name} — "
        "the reader has drifted from the tree and this gate would pass vacuously"
    )
    return {name for names in emitters.values() for name in names}


def test_the_hook_only_sends_names_the_gateway_accepts() -> None:
    accepted = set(client_postable_event_types())
    unaccepted = _names_the_hook_can_emit() - accepted
    assert not unaccepted, (
        f"a hook emits {sorted(unaccepted)}, which the gateway rejects with 400 — "
        "these events are lost without a trace on the client side"
    )


def test_the_gateway_accepts_nothing_no_client_sends() -> None:
    accepted = set(client_postable_event_types())
    unsent = accepted - _names_the_hook_can_emit()
    assert not unsent, (
        f"the gateway accepts {sorted(unsent)} from clients, but no hook under "
        f"{HOOKS_ROOT.name}/ sends them. Either an emitter lost a branch, or a "
        "server-only type was marked CLIENT and can now be forged by any caller."
    )


def test_the_server_only_types_stay_shut() -> None:
    """Stated as its own assertion because it is a security property, not a count.

    `knowledge_delivered` would let a caller inflate the very aggregate the product's
    delivery claim rests on, so it may never become postable.

    Its former companion, `user_data_deleted`, is checked by the test below instead:
    the audit row moved to its own table (AF-114) and the type was retired, so there
    is no member left to assert about — and "it is not client-postable" would pass
    vacuously for any string that simply does not exist.
    """
    accepted = set(client_postable_event_types())
    for event in (HookEvent.KNOWLEDGE_DELIVERED,):
        assert event.origin is HookEventOrigin.SERVER, event.name
        assert event.value not in accepted, (
            f"{event.value} is postable by a client — see this test's docstring"
        )


def test_the_retired_deletion_audit_type_does_not_come_back() -> None:
    """`user_data_deleted` is gone from the vocabulary AND from the wire (AF-114).

    Both halves matter, and neither implies the other. Re-declaring the string would
    let a writer file a legal erasure record back into the month-partitioned table
    retention drops; un-reserving proto value 6 would let a NEW type inherit the
    meaning of historical rows, which is the failure `hook_events.py` refuses to risk
    by never deriving the persisted string from a proto member's name.
    """
    assert "user_data_deleted" not in {event.value for event in HookEvent}
    assert "user_data_deleted" not in set(client_postable_event_types())

    proto_names = {
        member.name for member in ClientHookEventType  # type: ignore[misc]
    }
    assert "USER_DATA_DELETED" not in proto_names, (
        "proto value 6 was un-reserved — a new type would inherit the meaning of "
        "every historical row that carried it"
    )


# ---------------------------------------------------------------------------
# Seam six: the KEYS of the body, not just the event names
# ---------------------------------------------------------------------------


def _body_the_hook_posts() -> dict[str, object]:
    """The real body, produced by RUNNING the hook (AF-11 method): the program's `agent-telemetry`
    on a Read, against a stand-in Council that records what it is POSTed.

    Matching the program's source with a regex would test the reader's idea of it. Run, a renamed
    key or a value of the wrong type shows up here as a missing key or a failed assertion rather
    than as events the gateway silently drops.
    """
    with tempfile.TemporaryDirectory(prefix="hook-body-") as work:
        bodies = _run(
            {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s-1",
             "tool_input": {"file_path": "/proj/a.py"}},
            Path(work),
        )
    assert len(bodies) == 1, bodies
    return bodies[0]


def test_every_key_the_hook_posts_is_a_field_the_gateway_declares() -> None:
    """An undeclared key is dropped by pydantic without a word, and nobody finds out.

    The hook is fire-and-forget: it gets its 200 either way. So a field added on the
    client and forgotten on the route does not fail — it just never arrives, which is
    how `occurred_at` came to be a receipt time nobody had decided on (AF-93).
    """
    from api_gateway.routes.telemetry import HookEventBody  # noqa: PLC0415

    posted = set(_body_the_hook_posts())
    declared = set(HookEventBody.model_fields)
    undeclared = posted - declared
    assert not undeclared, (
        f"the hook posts {sorted(undeclared)}, which HookEventBody does not declare — "
        "pydantic drops them and the gateway forwards an event without them"
    )


def test_the_hook_states_when_the_event_happened() -> None:
    """Stated separately because it is the axis, not a field count.

    Without it the event time is whatever moment the POST reached the gateway, and
    `ingest_lag_seconds` measures that route's own rounding instead of a delay.
    """
    body = _body_the_hook_posts()
    assert "occurred_at_ms" in body, (
        "the hook stopped sending its own clock — every event it emits will be "
        "recorded as receipt-timed"
    )
    assert isinstance(body["occurred_at_ms"], int), (
        f"must arrive as a JSON number, not {body['occurred_at_ms']!r}: quoting it "
        "makes pydantic coerce a string, and a failed coercion becomes a 422 the "
        "fire-and-forget hook never sees"
    )
