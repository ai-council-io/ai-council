"""The one definition of a ``client_hook_event`` type (AF-25, AF-26).

Hand-written, and it lives in ``ai_council_shared`` since 2026-08-26, beside
``tenant_scope.py``. Both used to sit inside ``packages/proto-gen`` because the two
services that must agree about these strings — api-gateway, which accepts them from a
hook, and telemetry-service, which persists and reads them — "share nothing else but
proto". That was true of the DEPENDENCY GRAPH and irrelevant to the placement: they also
share ``ai_council_shared``, and the reason given for avoiding it (shared imports no
proto) was measured false in AF-87.

The property that reason protected — four bundles that depend on shared without
betterproto — is now held by a declaration, ``ai-council-shared[proto]``, with a gate on
both sides. See ``tenant_scope`` for the full reasoning; it is not repeated here, because
one explanation in two files drifts into two explanations.

## The defect this replaces

`client_hook_event.event_type` is a persisted string, and it had no definition
anywhere. Seven places restated it instead:

1. `converters._CLIENT_HOOK_EVENT_TYPE_MAP` — proto enum → persisted string;
2. `ingest._ALLOWED_HOOK_PAYLOAD_KEYS` — which payload keys the type may carry;
3. `repository` filters — seven literals (`"file_edit"`, `"file_read"`, …);
4. `api_gateway.routes.telemetry._EVENT_TYPE_MAP` — the INBOUND map, a hand-picked
   subset of five;
5. `api_gateway.telemetry_delivery.DELIVERY_EVENT_TYPE` — dead, with a docstring
   claiming the rollup read it (the rollup read its own copy);
6. `agent-telemetry.sh` — five names in bash, agreeing with (4) by coincidence (since HK-3.1
   the hook program's `agent-telemetry`, in Rust, read by the same gate);
7. the migrations, which restate them in SQL and must keep doing so.

Each copy failed differently, and only one failed in the right direction. (1)
raises on an unknown type. (2) returned an empty allowlist, so an unregistered
type had its whole payload stripped and the row stored empty — a configuration
failure handed to the reader as the fact "this delivery carried no entries",
which is the inversion AM-1.6.b exists to stop. (4) silently diverging from (6)
means hook events start collecting 400s and disappearing.

## Why one structure and not two beside each other

A `StrEnum` of names plus a table of metadata keyed by it is the same
hand-maintained registry with the same drift, one indirection later. Everything a
seam asks about an event type — its persisted string, its proto value, who may
produce it, what it may carry — is one member here, so adding a type is one tuple
and there is no second half to forget.

## Why `origin` is part of the contract

The inbound map is deliberately a SUBSET: a client may not post
`user_data_deleted` (it would forge a GDPR audit record) nor
`knowledge_delivered` (it would inflate the delivery aggregate the product is
measured by). That was true before this module and written down nowhere, held by
nobody. Stating the origin per type turns the gateway's map into a derivation and
makes the exclusions a declaration rather than an omission — and it is why an
exhaustiveness gate must NOT be pointed at that map: making it complete would
open both holes.

## Why `identifier_keys` is part of the contract

A payload key can hold a project-scoped FQN, and an FQN reaching telemetry raw is the
one thing AM-2.2 exists to prevent: a knowledge FQN's tail is a title slug, which is
project content. The SERVER-produced delivery record hashes its own identifiers before
it sends them, because it is the party that owns the rule. A CLIENT-produced one cannot
— hashing in bash would be a second copy of a security rule in a language with no tests
— so the gateway hashes what a client posts, and it needs to know WHICH keys hold
identifiers.

Declaring that here rather than in the gateway keeps the seam's whole answer in one
member, the same reason `origin` and `payload_keys` live here. It is a SEQUENCE, not a
set: the order is the priority the identifier budget is spent in — see
`identifier_keys_for`. The default is empty, and what makes the empty default safe is not
care: `tests/unit/test_hook_event_contract` requires every payload key of every
CLIENT-origin type to be classified — an identifier key, or a non-identifier with a
written reason — so a new key that holds FQNs fails the build until somebody says so.

## What holds the registry

`tests/unit/test_hook_event_contract/` derives the true set from the other side of
each seam: the proto enum (a type here that proto does not have, or the reverse,
fails by name), the live source tree (a restated literal fails by file and line),
and the hook script (a name the client sends that the gateway would refuse fails
by name). Per the `Correctness must not depend on a hand-maintained registry`
convention this is option 2 — the list stays, forgetting it cannot.
"""

from __future__ import annotations

from enum import Enum, StrEnum

from ai_council_proto.ai_council.telemetry.v1 import ClientHookEventType

__all__ = [
    "HookEvent",
    "HookEventOrigin",
    "client_postable_event_types",
    "identifier_keys_for",
    "payload_keys_for",
    "required_payload_keys_for",
]


class HookEventOrigin(Enum):
    """Who is allowed to produce an event of this type."""

    #: A Claude Code hook posts it through ``POST /telemetry/hook-events``, so the
    #: gateway must accept the name — and the client is untrusted input.
    CLIENT = "client"
    #: Only our own code produces it. Accepting it from a client would let anyone
    #: forge the record (a GDPR audit entry, a delivery the aggregate counts).
    SERVER = "server"


class HookEvent(StrEnum):
    """A ``client_hook_event.event_type``, with everything each seam asks of it.

    The member's ``value`` IS the persisted string, so a member can be compared
    with, and written to, the ``event_type`` column directly.
    """

    # Annotations, not members: an assignment-free name in an Enum body declares a
    # type for the attributes ``__new__`` sets below.
    proto: ClientHookEventType
    origin: HookEventOrigin
    payload_keys: frozenset[str]
    identifier_keys: tuple[str, ...]
    required_keys: tuple[str, ...]

    def __new__(
        cls,
        persisted: str,
        proto: ClientHookEventType,
        origin: HookEventOrigin,
        payload_keys: frozenset[str],
        identifier_keys: tuple[str, ...] = (),
        required_keys: tuple[str, ...] = (),
    ) -> HookEvent:
        member = str.__new__(cls, persisted)
        member._value_ = persisted
        member.proto = proto
        member.origin = origin
        member.payload_keys = payload_keys
        member.identifier_keys = identifier_keys
        member.required_keys = required_keys
        return member

    # `file_path` is a RAW relative path, and these two members are the only event types
    # whose payload may carry one: this allowlist strips every key it does not name
    # (AF-115), so the exception is narrow and fail-closed by construction. It is NOT the
    # only carrier in the telemetry -- see the last paragraph.
    #
    # **It is APPLIED and NOT YET DECIDED, and that is why this comment exists.** Audit
    # item AF-D1 holds the open choice: (a) keep the path and say so in an ADR, because
    # hook analytics without a path answers nothing; or (b) hash it in the hook and give
    # up linking an event to a file. Neither has been chosen — read this as a statement
    # of what the code does, never as the decision itself.
    #
    # Live on 2026-08-27: `file_read` 14 496 rows and `file_edit` 17 848, ALL of them
    # carrying `file_path`. So (b) is not a tail case; it changes every row of both types.
    #
    # And whoever takes (b): the payload is not the only carrier. The same path also sits
    # in `session_outcome.files_touched_again_24h`, so hashing only here would leave two
    # incompatible forms of one fact in one database.
    FILE_READ = (
        "file_read",
        ClientHookEventType.FILE_READ,
        HookEventOrigin.CLIENT,
        frozenset({"file_path"}),
    )
    FILE_EDIT = (
        "file_edit",
        ClientHookEventType.FILE_EDIT,
        HookEventOrigin.CLIENT,
        frozenset({"file_path"}),
    )
    SESSION_START = (
        "session_start",
        ClientHookEventType.SESSION_START,
        HookEventOrigin.CLIENT,
        frozenset({"git_head", "project_id", "agent"}),
    )
    SESSION_END = (
        "session_end",
        ClientHookEventType.SESSION_END,
        HookEventOrigin.CLIENT,
        # `how` says who learned the end when the agent hands no event for it: `swept`, written by
        # the hook program when the sweep of abandoned sessions files the end. Absent on every
        # end the agent itself reported.
        frozenset({"git_head", "how"}),
    )
    USER_PROMPT_LENGTH = (
        "user_prompt_length",
        ClientHookEventType.USER_PROMPT_LENGTH,
        HookEventOrigin.CLIENT,
        # Byte count only — the prompt text never leaves the hook's process.
        frozenset({"byte_count"}),
    )
    #: `user_data_deleted` was here. The GDPR cascade's audit row moved to its own
    #: `data_deletion_audit` table (AF-114): it was never a session event, it was
    #: filed under a `gdpr-delete-<uuid>` session nobody ran, and it sat in the
    #: month-partitioned table retention is meant to drop — which a legal record of an
    #: erasure may not do. Nothing writes the string any longer and migration 018
    #: moved the rows, so a member for it would be a vocabulary entry that lies about
    #: what this table can contain. Proto value 6 is reserved, not reused.
    #: Context handed to the Read hook (AM-2.3.c). SERVER because the api-gateway
    #: records what it SENT: the identifier rule (AM-2.2) is Python with tests, and
    #: a second copy of it in bash would drift. `delivered` holds identifiers that
    #: rule already sanitised — hashed tails, no title, no path, no branch.
    KNOWLEDGE_DELIVERED = (
        "knowledge_delivered",
        ClientHookEventType.KNOWLEDGE_DELIVERED,
        HookEventOrigin.SERVER,
        # `addressed` is the subset of `delivered` that arrived carrying the anchor that
        # matched — the reason a reader can see. Recorded because these rows are the
        # evidence a weighting rule would learn from, and without it that rule cannot
        # tell a bad link from a mute delivery of a good one. All three sessions spent
        # 2026-08-22/23 in the second case; a rule blind to it would learn our mistake.
        frozenset(
            {
                "project_id",
                "delivered",
                "addressed",
                "candidates",
                "kinds",
                # What the hook may quote back to say what it DID with this delivery.
                # Minted here rather than derived from the session and the moment,
                # because a delivery is not the only thing a session does in a
                # millisecond, and a report that cannot name its delivery would have
                # to be matched by proximity — a guess wearing a join's clothes.
                "delivery_id",
                # WHICH agent of that session was handed this. A subagent's hook payload
                # carries the PARENT's session id, so a row naming only the session says a
                # delivery reached a conversation, not a reader. No filter reads it since
                # KC-0.1: what a reader holds is said by its own hook (`held`), not looked up
                # in these rows. It stays because this row is the only server-side record of
                # which agent a delivery reached. Absent on every row written before this key
                # existed, and those were all the main agent's.
                "agent_id",
                # The entries this answer HELD BACK — ones the reader's own hook said it already
                # holds whole, so the server sent their addresses instead of their bodies
                # (ADR-157, KC-0.1). Apart from `delivered` because the two are different
                # claims: `delivered` is what the hook was handed and `knowledge_access_daily`
                # counts an impression per identifier in it, while these reached nobody. Named
                # at all because the feed was the admin's only view of a delivery and showed
                # them as a subtraction — `candidates: 4` over two addresses, with the other
                # two unnameable (2026-10-15; 2.40 held back per file touch in the week before).
                "withheld",
            },
        ),
        # Hashed by the producer, which is this server. Declared all the same: the
        # field says what the key HOLDS, and a reader that has to know whether an
        # identifier is safe must not have to know which side wrote the row.
        #
        # `addressed` is a SUBSET of `delivered`, which is why the sanitiser
        # deduplicates within a key and never across them — see
        # `api_gateway.telemetry_delivery.sanitise_client_payload`. `withheld` is
        # DISJOINT from both and comes last: the cap is spent in this order, and an
        # entry the reader was handed tells a reader more than one it already held.
        ("delivered", "addressed", "withheld"),
    )
    #: What the HOOK did with a delivery, keyed to it by `delivery_id` (AF Lever 4).
    #:
    #: CLIENT, unlike its neighbour above, and the two are not the same claim. A client
    #: may not assert what the SERVER sent — that would inflate the aggregate the
    #: product is measured by. What the client itself RENDERED is a fact only the client
    #: holds, the same standing as `file_read`: nobody else was there.
    #:
    #: Why it exists at all: `knowledge_delivered` is written when the gateway BUILDS
    #: the response, so a formatter crash, an empty render and a whole body were the
    #: same row. Measured over 1 429 delivery/impression pairs — 819 confirmed shown
    #: (57 %), 314 provably not (21 %), 296 unknown — and the 21 % is what a delivery
    #: record cannot see about itself.
    #:
    #: **Blind spot, stated where it is read**: this reports what the hook rendered and
    #: handed over. It cannot see the client evicting the tail of an oversized
    #: `additionalContext` (measured near 10 000 characters), so `whole` and `quoted`
    #: are an UPPER BOUND on what an agent actually saw.
    KNOWLEDGE_RENDERED = (
        "knowledge_rendered",
        ClientHookEventType.KNOWLEDGE_RENDERED,
        HookEventOrigin.CLIENT,
        # Four tiers, each a comma-joined identifier list, together partitioning the
        # knowledge entries the delivery carried. Four keys rather than one key with a
        # tier per entry, because the rollup adds a column per tier and a positional
        # pairing between two lists is the shape `kinds` above already had to correct.
        frozenset(
            {
                "project_id",
                "delivery_id",
                "whole",
                "quoted",
                "named",
                "not_shown",
            },
        ),
        # Ordered most expensive first: this is the order the identifier budget is
        # spent in, so a report too wide for one event loses its cheapest tier
        # rather than an arbitrary one.
        ("whole", "quoted", "named", "not_shown"),
    )
    #: A recollection the hook OFFERED: the agent kept naming a subject the base
    #: already holds an entry on, and the recall hook said so.
    #:
    #: CLIENT, like its neighbour above and for the same reason: what the hook offered
    #: is a fact only the hook holds. Before this existed the mechanism left NO trace in
    #: Council — the hint goes to `additionalContext`, the client does not print it to
    #: the person, and `/knowledge-similar` records nothing — so an operator could not
    #: tell a working recall from one that never fires. That is the gap the convention
    #: `admin-observability-lives-in-the-council-ui` forbids.
    #:
    #: **It carries no TERM, and that is a decision rather than an omission.** The word
    #: is one the AGENT typed in its own reasoning, which makes it project content in
    #: the sense this table's standing contract forbids — and the identifier rule
    #: already refuses a branch name OUTRIGHT, rather than hashing it, for exactly this
    #: reason: a free-text token routinely carries a customer's name or a ticket id.
    #: A term is drawn from freer text than a branch name is. So what travels is the
    #: entry's ADDRESS (tail hashed, like every knowledge identifier here) plus counts,
    #: and the surface that renders it says the word is not recorded rather than leaving
    #: a reader to think it went missing.
    #:
    #: The cost of that choice, stated: the timeline row cannot name the entry's title.
    #: Resolving one means matching hashed addresses against candidates the way
    #: rag-service does for the most-read panel (`rejoin_access`), which is a join this
    #: read path does not have. Named here so the next reader finds the road rather than
    #: concluding the title was forgotten.
    #:
    #: **Blind spot, stated where it is read**: this says a recollection was OFFERED. It
    #: does not say the agent read the entry, and the recall hook's (`council-hooks recall-trigger`) own two limits —
    #: it does not fire when the subject was named in someone else's vocabulary, and it
    #: does not fire when material was delivered and not adopted — are limits of the
    #: hint, not of this row.
    KNOWLEDGE_RECALLED = (
        "knowledge_recalled",
        ClientHookEventType.KNOWLEDGE_RECALLED,
        HookEventOrigin.CLIENT,
        frozenset(
            {
                "project_id",
                # The entries the hint named, as addresses. Hashed by the gateway's
                # sanitiser, like every identifier key on this vocabulary.
                "recalled",
                # How many times the agent had used the word, summed over the hints in
                # this emit. The one fact the agent could not have got from the entry
                # itself, and the one that makes the row about the READER rather than
                # about the base.
                "uses",
                # How many hints this emit carried. One event per emit rather than one
                # per hint: the hook sends once, after its text is out, and a reader
                # counting recollections must not have to join rows by timestamp.
                "hints",
            },
        ),
        ("recalled",),
        # Without these two the row says NOTHING: not which entry was recalled, not even
        # which project it belongs to. The gateway refuses such an event instead of storing
        # it, and the check runs AFTER sanitisation on purpose — an address that fails the
        # identifier rule arrives empty, which is exactly the defect measured on 2026-10-14
        # (the hook sent the short fqn and every row landed with `recalled: ""`). One such
        # row is still in the stand's telemetry; it is what this declaration exists to stop.
        ("project_id", "recalled"),
    )
    #: What happened to the completion checkpoint at the end of a turn — `completion-check.sh`.
    #:
    #: CLIENT, like its two neighbours: whether the hook got the checklist in the time it could
    #: afford is a fact only the hook holds. The server knows it answered; it cannot know the
    #: caller had already stopped waiting.
    #:
    #: **Both outcomes travel, and that is the point.** Until 2026-10-16 a miss produced one line
    #: in the hook's own log on the machine it happened on, so an administrator asking "how often
    #: does the checklist not arrive?" had nowhere to look (the convention
    #: `admin-observability-lives-in-the-council-ui`). Measured over two log generations that day:
    #: 3 deliveries against 9 misses. Recording only the miss would give that question a
    #: numerator and no denominator, and a rate over an unknown population is not a rate
    #: (`A metric that cannot be computed says so, and never reports zero`).
    #:
    #: `outcome` is a closed set the hook prints — `delivered` | `missed` — read by comparison,
    #: never by truthiness. `waited_ms` is how long the hook actually waited, and `curl_rc`
    #: curl's own code (28 is its timeout), so a miss can be told from a refusal or an outage
    #: without opening a log — or `too-large`: the checklist came, but did not fit the agent's
    #: turn-end channel after a second ask, so the model was told to check by hand instead.
    #:
    #: It carries NO identifiers and no paths: the project id is the whole of what it says about
    #: the project, and the files of the turn are already in `file_edit`.
    #:
    #: **Blind spot, stated where it is read**: this says the hook did or did not GET the
    #: checklist. Whether the agent then read it is `knowledge_rendered`'s question for a
    #: delivery, and the checkpoint has no equivalent — a blocked stop puts the text in front of
    #: the model, and nothing here observes it being used.
    COMPLETION_CHECKPOINT = (
        "completion_checkpoint",
        ClientHookEventType.COMPLETION_CHECKPOINT,
        HookEventOrigin.CLIENT,
        frozenset({"project_id", "outcome", "waited_ms", "curl_rc"}),
        (),
        # A row with no project or no outcome is unreadable: it would count towards neither
        # side of the rate it exists for.
        ("project_id", "outcome"),
    )


def client_postable_event_types() -> dict[str, ClientHookEventType]:
    """The inbound map: what a hook may post, and the proto value it becomes.

    Derived rather than listed, so a new event type is refused by the gateway until
    someone declares it client-originable — the safe default. Its counterpart, the
    set of names the hook script can emit, is checked against this by
    ``tests/unit/test_hook_event_contract/test_client_and_gateway_agree.py``.
    """
    return {
        event.value: event.proto
        for event in HookEvent
        if event.origin is HookEventOrigin.CLIENT
    }


def identifier_keys_for(event_type: str) -> tuple[str, ...]:
    """Payload keys of this ``event_type`` whose value is a list of FQNs, in priority order.

    Empty for a type that carries none, and empty for a type that is not in the
    vocabulary at all — the two are the same answer here on purpose. This drives
    SANITISATION, and an unregistered type is refused a few lines earlier by
    :func:`client_postable_event_types`; returning ``None`` for it would give the
    caller a third case to handle that cannot occur.

    A sequence rather than a set, because the order is load-bearing twice over: it
    decides which key keeps its entries when one event exceeds the identifier cap, and
    a set of strings does not iterate in a stable order across processes at all
    (``PYTHONHASHSEED``), so a set here would make a truncated event's contents differ
    between two gateways serving the same request.
    """
    try:
        return HookEvent(event_type).identifier_keys
    except ValueError:
        return ()


def required_payload_keys_for(event_type: str) -> tuple[str, ...]:
    """Payload keys without which a row of this ``event_type`` means nothing.

    Empty for a type that declares none, and empty for a type that is not in the
    vocabulary at all — the same answer for the same reason as
    :func:`identifier_keys_for`: an unregistered type is refused earlier, so a third
    case here could not occur.

    A declaration rather than a branch in the route. A per-type `if` in the gateway is a
    registry the author of event type N+1 does not open, and this project has paid for that
    shape often enough to have a rule about it; declared here, the refusal reaches a new
    event type the day it is added.
    """
    try:
        return HookEvent(event_type).required_keys
    except ValueError:
        return ()


def payload_keys_for(event_type: str) -> frozenset[str] | None:
    """Payload keys allowed on this persisted ``event_type``, or ``None``.

    ``None`` means the type is not in the vocabulary at all. Callers must not read
    that as "no keys allowed": stripping a whole payload because a type went
    unregistered is how a registration bug becomes a claim about the project.
    """
    try:
        return HookEvent(event_type).payload_keys
    except ValueError:
        return None
