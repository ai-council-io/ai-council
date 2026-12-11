"""Which identifiers may reach telemetry, and in what form (AM-2.2).

The result-side fingerprint (AM-2.1) carries counts and shapes. Downstream needs
identity as well — an access aggregate keyed by entry, a retention score, a
curator signal — so the question is what form an identifier may take in a table
whose standing contract is that no row contains user content.

## The rule

An address is recorded only when the address grammar names its kind one of
`RECORDABLE_KINDS` — knowledge or a convention, the kinds the product reads back
(the MCP Live feed resolves exactly these; `tests/unit/test_rag/
test_telemetry_records_only_what_the_product_reads_back.py` holds the two equal).
Everything else is not recorded at all, in any form:

* **A code-entity FQN** embeds a repository path
  (``file/ai-council/ui/src/features/chat/ChatInput.tsx``). Bare, as the
  formatters usually render it, it has no ``<pid>::`` and no kind. With the project
  prefix (``<pid>::java_function/…``, which a tool answer can carry) its kind is not
  recordable. Not "hashed instead": the tail's hash has no key, so the hash of a
  known path is recovered by hashing candidate paths (KR-53, defect
  ``knowledge/note/dbc057a0abc14e76b60f49450b9d98a5``).
* **A branch name** has no ``<pid>::`` either, and is not recorded at all
  (ADR-061). A hash of a branch is still a per-branch identifier, and branch names
  routinely carry ticket ids and customer names. Presence is reported separately
  as ``branch_provided``.
* **A knowledge or convention FQN** keeps its project id and its type, and its
  tail is hashed.

The kinds are named once, beside the grammar, and nowhere else: a reader of stored
addresses splits them with `identifier_kind`, telemetry-service applies the same
grammar in SQL (`address_rule`), and the one purge of addresses written before the
rule held them (telemetry-service migration 025) deletes what this module would
refuse.

## Why the tail is hashed, where the roadmap said "as-is"

The roadmap reasoned that a knowledge FQN carries no path and no branch, so it
could be written unchanged. That holds for one of the two forms this project
produces:

    <pid>::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4
    <pid>::knowledge/note/adding-a-new-mcp-tool-required-telemetry-steps

The second is a slug of the entry's TITLE. A title is neither a path nor a branch,
so it passes the roadmap's literal test — and it is project content, which the
invariant behind that test forbids. Hashing the tail keeps the roadmap's intent
(identify the entry, and know what KIND it was) while keeping the content out.

Nothing is lost downstream. The identifier is stable, so it can be counted; it is
derived by a plain digest with no salt, so a reader holding a candidate FQN can
hash it and match — which is all the aggregate and the UI need in order to say
"this entry is read often".
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

__all__ = [
    "MAX_IDENTIFIERS_PER_EVENT",
    "RECORDABLE_KINDS",
    "AddressRule",
    "address_rule",
    "identifier_kind",
    "is_recordable",
    "safe_identifier",
    "safe_identifiers_from_rendered",
]

#: One answer must not be able to flood an event (and a partition) with rows.
#: A response delivering more than this many distinct entries is already past the
#: point where per-entry attribution tells anyone anything.
MAX_IDENTIFIERS_PER_EVENT = 50

_HASH_BYTES = 8

#: ``<pid>::<kind>/<tail>`` — knowledge, conventions, anything project-scoped.
_PROJECT_SCOPED = re.compile(
    r"^(?P<pid>[0-9a-fA-F-]{36})::(?P<kind>[a-z_]+)/(?P<type>[a-z_]+)/(?P<tail>.+)$",
)
#: ``<pid>::<kind>/<tail>`` with no type segment (e.g. ``::convention/<slug>``).
_PROJECT_SCOPED_FLAT = re.compile(
    r"^(?P<pid>[0-9a-fA-F-]{36})::(?P<kind>[a-z_]+)/(?P<tail>.+)$",
)
#: The pieces of the address grammar that say what KIND an address names: a project id, the separator, a
#: kind, a slash and something after it. Written once and read the same way here (`identifier_kind`) and by
#: the telemetry query that lists only knowledge (`address_rule`, KR-50), so they are one rule rather than
#: two copies that drift. The pattern uses only the regular-expression syntax Python's `re` and PostgreSQL's
#: ARE read alike — `\A`, `\Z`, bracket sets — and the id's length is checked by where the separator stands,
#: not by a bounded repeat: PostgreSQL spends ~30 µs a row on `{36}` (2026-11-17, the stand: 3.5 s against
#: 0.63 s over 112 830 aggregate rows). The id's characters exclude `:`, so its run ends at the separator.
_PID_CHARS = r"[0-9a-fA-F-]"
_PID_LENGTH = 36
_SEPARATOR = "::"
_KIND = r"[a-z_]+"


def _address(kind: str) -> str:
    return rf"\A{_PID_CHARS}+{_SEPARATOR}{kind}/[^\n]+\Z"


_ADDRESS = re.compile(_address(rf"(?P<kind>{_KIND})"))

#: The kinds of address telemetry keeps: what the product reads back — knowledge entries and project
#: rules (KR-53). Held equal to the reader by a test, not by memory (module docstring).
RECORDABLE_KINDS: tuple[str, ...] = ("knowledge", "convention")


@dataclass(frozen=True)
class AddressRule:
    """What a stored address of one kind is, for a query to apply where the address is stored.

    An address is of the kind when it matches `pattern` AND its first `separator` starts at `separator_at`
    (1-based, as SQL's `strpos` counts) — in PostgreSQL: `fqn ~ pattern AND strpos(fqn, separator) =
    separator_at`. `identifier_kind` applies the same two parts.
    """

    pattern: str
    separator: str
    separator_at: int
#: Where an identifier is DELIVERED rather than merely mentioned: a dedicated
#: element, or an ``fqn=`` attribute. Prose inside a knowledge body is not a
#: delivery and must not be harvested — quoting a path in an entry does not mean
#: the entry about that path was handed over.
_DELIVERED = re.compile(r"<fqn>([^<]+)</fqn>|\bfqn=\"([^\"]+)\"")


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=_HASH_BYTES).hexdigest()


def is_recordable(value: str) -> bool:
    """Whether the address grammar names *value*'s kind one of `RECORDABLE_KINDS`.

    It reads *value* exactly as written, like `identifier_kind`. A branch name and a
    bare code-entity FQN have no ``<pid>::`` and name no kind; a prefixed code entity
    names a kind that is not recordable. What passes is a knowledge or a convention
    address — before hashing or after, since hashing keeps the project id and kind.
    """
    return identifier_kind(value) in RECORDABLE_KINDS


def safe_identifier(value: str) -> str:
    """Render one identifier in the form telemetry may keep, or ``""`` to drop it.

    Kept only when `is_recordable` (surrounding whitespace stripped first): a knowledge
    or convention FQN, its tail hashed. Everything else — a branch name, a code entity
    with or without the project prefix, anything the address grammar does not read —
    returns an empty string, so a caller filtering on truthiness does the right thing
    by default.
    """
    text = value.strip()
    if not text or not is_recordable(text):
        return ""

    scoped = _PROJECT_SCOPED.match(text)
    if scoped:
        return (
            f"{scoped['pid']}::{scoped['kind']}/{scoped['type']}/"
            f"h{_digest(scoped['tail'])}"
        )

    flat = _PROJECT_SCOPED_FLAT.match(text)
    if flat:
        return f"{flat['pid']}::{flat['kind']}/h{_digest(flat['tail'])}"

    return ""


def identifier_kind(value: str) -> str:
    """The KIND an identifier names — ``knowledge``, ``convention`` — or ``""``.

    ## What it does not do

    It reads the identifier's own grammar and nothing else. It cannot say whether
    the thing named still exists, and it never guesses: a string that is not a
    project-scoped identifier gets ``""``, not a default kind.

    ## Why it exists here

    `safe_identifier` deliberately keeps this segment (see the module docstring:
    a knowledge or convention FQN "keeps its project id and its type"), because the
    two kinds travel the same `delivered` field and afterwards only the identifier
    tells them apart. Every reader that resolves ONE kind therefore needs to see the
    others coming — and the reader that could not was found labelling conventions
    with its own failure twice: 221 impressions marked "never seen", and the access
    panel reporting a live convention as an entry that no longer exists.

    So the predicate lives beside the grammar rather than in each reader. Two copies
    of one rule drift, and the drift is invisible: both look right in isolation.

    It reads the address exactly as written, surrounding whitespace included, because
    the SQL form of the same rule (`address_rule`) cannot strip what it judges.
    A stored address has none: `safe_identifier` writes it.
    """
    scoped = _ADDRESS.match(value)
    if not scoped or value.find(_SEPARATOR) != _PID_LENGTH:
        return ""
    return scoped["kind"]


def address_rule(kind: str) -> AddressRule:
    """The rule a stored address of `kind` satisfies, for a query to apply where the address is stored.

    `identifier_kind(a) == kind` exactly when `a` satisfies it: both are built from one grammar, and
    `tests/integration/test_knowledge_access_rollup.py::TestTheKindIsReadByOneRule` holds the two equal
    through the telemetry read on a corpus of every kind and its traps.
    """
    if not re.fullmatch(_KIND, kind):
        raise ValueError(f"not an address kind: {kind!r}")
    return AddressRule(pattern=_address(kind), separator=_SEPARATOR, separator_at=_PID_LENGTH + 1)


def safe_identifiers_from_rendered(rendered: object) -> list[str]:
    """Harvest the identifiers an answer actually delivered, already made safe.

    The extractor sees the rendered answer, so that is where these come from.
    Deduplicated (a repeat in one answer is one delivery) and bounded, in the
    order first seen so the list is deterministic and diffable.
    """
    if not isinstance(rendered, str) or not rendered:
        return []

    out: list[str] = []
    seen: set[str] = set()
    for match in _DELIVERED.finditer(rendered):
        raw = match.group(1) or match.group(2) or ""
        safe = safe_identifier(raw)
        if safe and safe not in seen:
            seen.add(safe)
            out.append(safe)
            if len(out) >= MAX_IDENTIFIERS_PER_EVENT:
                break
    return out
