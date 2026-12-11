"""A payload key a CLIENT can fill is classified before it can carry anything (Lever 4).

The gateway hashes what a client posts, and it decides WHAT to hash by asking the
vocabulary which keys hold identifiers (`identifier_keys`). That makes the declaration
load-bearing in the one direction nothing else can see: a key that holds FQNs and is
NOT declared is forwarded raw, and a raw knowledge FQN's tail is a title slug, which is
project content this table may never hold (AM-2.2).

Nothing catches that. It is not a type error, not a lint, and not a failing test — the
event is accepted, stored and counted exactly as before, with content in it. The
sanitiser cannot catch it either: it judges keys, and a key nobody declared is a key it
was never told about. So the hole is closed from this side instead, by refusing to build
until every payload key of every CLIENT-origin type has an answer:

* it is an identifier key, and the gateway sanitises it; or
* it is named below with a written reason why its value cannot be an FQN.

Both halves are needed, and the second is where the work is. A reason is not decoration:
`file_path` IS project content and is carried anyway, by a decision (AF-115 / AF-D1)
that is still open — writing that down is what keeps the exception from reading as an
oversight the next auditor either copies or "fixes".

The table is keyed by (type, key) rather than by type, so a reason cannot grow into a
licence for a whole event, and it is checked for staleness below: a reason describing a
key that no longer exists covers nothing and would otherwise sit here forever looking
like coverage.

Two keys of two types can share one reason — `file_path` is one decision, not two — and
that is written as `see <type>.<key>`, which the gate RESOLVES. It is a reference and not
a shrug precisely because it has to land: a reference to a pair that is not in the table,
or to another reference, fails. Restating the prose instead was the alternative and this
base has a name for where that goes — one explanation in two places becomes two
explanations.

Reverted controls, all three run 2026-09-08:

* `"whole"` dropped from KNOWLEDGE_RENDERED's `identifier_keys`, left in `payload_keys`
  → 1 failed, naming `knowledge_rendered.whole`;
* a `"note"` key added to `payload_keys` and classified nowhere → 1 failed, naming
  `knowledge_rendered.note`;
* `"whole"` misspelled `"wohle"` in `identifier_keys` → **2** failed. Two, not one, and
  that is the point of the second assertion: the classification test reports the real
  key as unclassified, while the payload-membership test reports the typo. Either alone
  would have sent the reader to fix the wrong half.
"""

from __future__ import annotations

import re

from ai_council_shared.hook_events import HookEvent, HookEventOrigin

#: (event type, payload key) → why this key cannot carry a project-scoped FQN.
#:
#: Only CLIENT-origin types need an entry: a SERVER-origin payload is built by code
#: that already applied the rule to its own identifiers.
NON_IDENTIFIER_REASONS: dict[tuple[str, str], str] = {
    (
        "file_read",
        "file_path",
    ): "a raw relative path, carried deliberately and under an OPEN decision (AF-D1). "
    "Not an FQN: it has no `<pid>::` prefix, so `safe_identifier` would refuse it "
    "rather than hash it, and hashing it here would leave two incompatible forms of "
    "one fact in one database (`session_outcome.files_touched_again_24h` holds the "
    "same path unhashed).",
    ("file_edit", "file_path"): "see file_read.file_path",
    (
        "session_start",
        "git_head",
    ): "a commit sha: forty hex characters, no project content, and the same value "
    "for every user of the repository.",
    ("session_end", "git_head"): "see session_start.git_head",
    (
        "session_end",
        "how",
    ): "a word the hook program itself wrote — `swept` today — saying who learned the end when "
    "the agent handed the hook no event for it: names software behaviour, never a person, a "
    "project or a file.",
    (
        "session_start",
        "agent",
    ): "the id of the agent the hook program runs under (`codex`, `qwen-code`) from Council's own "
    "registry: names software, never a person or project content.",
    (
        "session_start",
        "project_id",
    ): "the project's own uuid. It is the PREFIX an identifier carries, not an "
    "identifier: it names the tenant a row already belongs to and reveals nothing "
    "the row does not.",
    ("knowledge_rendered", "project_id"): "see session_start.project_id",
    ("completion_checkpoint", "project_id"): "see session_start.project_id",
    (
        "completion_checkpoint",
        "outcome",
    ): "one of two words the hook prints itself — `delivered` or `missed`. A closed set, "
    "not a value read from the project.",
    (
        "completion_checkpoint",
        "waited_ms",
    ): "a duration in milliseconds, measured by the hook's own clock.",
    (
        "completion_checkpoint",
        "curl_rc",
    ): "curl's own exit code — a small integer from the transport, with nothing of the "
    "project in it (28 is its timeout, which is the case this event exists for).",
    (
        "user_prompt_length",
        "byte_count",
    ): "a count. The prompt text never leaves the hook's process, which is the whole "
    "point of sending its length instead.",
    (
        "knowledge_rendered",
        "delivery_id",
    ): "a `uuid4().hex` the gateway minted for one delivery and handed back in the "
    "response. Server-generated and content-free by construction — that is why it is "
    "minted rather than derived from the session and the moment.",
    ("knowledge_recalled", "project_id"): "see session_start.project_id",
    (
        "knowledge_recalled",
        "uses",
    ): "a count of how many times the agent had said the word. The word itself is "
    "deliberately not sent — it is a token out of the agent's own reasoning, which the "
    "identifier rule refuses the way it refuses a branch name rather than hashing it.",
    (
        "knowledge_recalled",
        "hints",
    ): "a count of the hints one emit carried, at most two by the hook's own candidate "
    "limit. A number with no project content in it at all, and the reason it is here is "
    "so a reader counting recollections need not join rows by timestamp.",
}

#: A reason that defers to another pair's. Anchored whole, so "see the ADR" is prose and
#: fails the length check like any other shrug.
_REFERENCE = re.compile(r"^see ([a-z_]+)\.([a-z_]+)$")

#: Below this, a "reason" is a gesture at one. Eight words is not a quality bar — it is
#: the floor under which nobody has said what the value IS.
_MIN_REASON_WORDS = 8

CLIENT_TYPES = [e for e in HookEvent if e.origin is HookEventOrigin.CLIENT]


def test_every_payload_key_a_client_can_fill_is_classified() -> None:
    unclassified = [
        f"{event.value}.{key}"
        for event in CLIENT_TYPES
        for key in sorted(event.payload_keys)
        if key not in event.identifier_keys
        and (event.value, key) not in NON_IDENTIFIER_REASONS
    ]
    assert not unclassified, (
        f"{unclassified} can be filled by a client and nothing says whether the value "
        "may be an FQN. Declare it in `identifier_keys` so the gateway hashes it, or "
        "add a reason to NON_IDENTIFIER_REASONS saying why it cannot be one. Left "
        "unanswered, the value is forwarded to telemetry exactly as the client typed it."
    )


def test_no_reason_describes_a_key_that_is_gone() -> None:
    """A stale reason covers nothing and looks exactly like coverage.

    This is the anti-vacuity half: without it, renaming a key would leave its reason
    behind, the new name would fall through to the test above, and the pair would read
    as "two classified keys" to anyone counting rows rather than checking them.
    """
    live = {
        (event.value, key)
        for event in CLIENT_TYPES
        for key in event.payload_keys
    }
    stale = sorted(pair for pair in NON_IDENTIFIER_REASONS if pair not in live)
    assert not stale, (
        f"{stale} no longer exists — the key was renamed or removed. Delete the reason: "
        "kept, it protects nothing and hides that the replacement is unclassified."
    )


def test_a_reason_is_a_sentence_and_not_a_shrug() -> None:
    """The cheapest way to defeat the gate above is to write `""` and move on.

    A `see <type>.<key>` reference is resolved and judged on what it points AT, one hop
    only — a chain of references is how "everything is explained somewhere" becomes true
    and useless.
    """
    too_short: list[str] = []
    for (event_type, key), reason in NON_IDENTIFIER_REASONS.items():
        reference = _REFERENCE.match(reason)
        resolved = (
            NON_IDENTIFIER_REASONS.get((reference[1], reference[2]), "")
            if reference
            else reason
        )
        if _REFERENCE.match(resolved) or len(resolved.split()) < _MIN_REASON_WORDS:
            too_short.append(f"{event_type}.{key}")
    assert not sorted(too_short), (
        f"{sorted(too_short)} carry a reason too short to be one — or a reference that "
        "resolves to nothing, or to another reference. Say what the value IS and why "
        "that cannot be a project-scoped FQN."
    )


def test_a_reference_points_at_a_reason_that_exists() -> None:
    """Stated separately from the length check because it fails for a different cause.

    The length check answers "did anyone explain this?"; this one answers "does the
    place they pointed at still exist?". Merged, a renamed target would be reported as
    an unwritten reason and the author would write a second copy of the prose — which
    is the outcome the reference was chosen to avoid.
    """
    dangling = sorted(
        f"{event_type}.{key} -> {reason}"
        for (event_type, key), reason in NON_IDENTIFIER_REASONS.items()
        if (match := _REFERENCE.match(reason))
        and (match[1], match[2]) not in NON_IDENTIFIER_REASONS
    )
    assert not dangling, f"{dangling} defer to a pair this table does not hold"


def test_an_identifier_key_is_a_key_the_payload_actually_has() -> None:
    """Declared on both types, because SERVER-origin payloads are sanitised too.

    A typo here is silent in the worst way: `identifier_keys_for` returns the misspelled
    name, the sanitiser finds no such key in the payload, skips it, and the real key
    goes through untouched. Nothing raises and nothing is hashed.
    """
    for event in HookEvent:
        undeclared = sorted(set(event.identifier_keys) - event.payload_keys)
        assert not undeclared, (
            f"{event.value} declares {undeclared} as identifier keys, but its "
            "payload_keys does not contain them — the sanitiser would silently skip "
            "the key it was pointed at"
        )


def test_the_identifier_keys_are_ordered_and_stated_once() -> None:
    """A sequence, because the order decides who keeps their entries under the cap.

    A `frozenset` here would compile, read fine, and iterate in an order that varies
    between processes (`PYTHONHASHSEED`) — so two gateways serving the same oversized
    report would truncate it differently, and neither would be wrong.
    """
    for event in HookEvent:
        assert isinstance(event.identifier_keys, tuple), (
            f"{event.value}.identifier_keys is {type(event.identifier_keys).__name__}; "
            "the identifier budget is spent in this order, so it must be a sequence"
        )
        assert len(set(event.identifier_keys)) == len(event.identifier_keys), (
            f"{event.value} names a key twice — under the cap it would be charged twice"
        )
