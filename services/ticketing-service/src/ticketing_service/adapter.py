"""TicketAdapter protocol + wire-neutral dataclasses (ADR-056).

Mirrors ``forge_service/adapter.py``: a Protocol every ticket-system adapter
(``GitHubIssuesAdapter`` — ADR-173, and any a build's extension registers)
implements, plus the
provider-neutral exchange dataclasses between adapters and the servicer / poll activity.

Design constraints (same rationale as the forge adapter):

* **Protocol, not ABC** — adapters may be wrapped (retry, circuit-breaker) and
  subclassing discipline is neither necessary nor desirable. ``@runtime_checkable``
  is deliberately omitted; static checking (pyright) plus per-adapter unit tests
  enforce conformance.
* **IDs are strings** — Redmine issue ids and GitHub issue numbers are numeric and Jira's
  are keys (``KC-12``); treating them as opaque strings keeps the surface uniform across
  providers. A GitHub
  number is unique only within its repository, so an adapter that needs the scope takes
  the binding's ``project_identifier`` beside the id.
* **Timestamps are aware UTC** — naive datetimes are a bug.
* **Pure data movement** — one adapter instance serves one authenticated user
  (their API key); it owns its ``httpx.AsyncClient``. No caching, no state, no
  fingerprint watermark here — change detection is the poll activity's job.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, Protocol

# Probe status vocabulary — kept in sync with the proto ``TicketSourceStatus.status``.
# ``NO_CREDENTIAL`` is decided by the servicer (before an adapter exists); the
# adapter probe covers the credential-present outcomes.
STATUS_OK = "OK"
STATUS_NO_CREDENTIAL = "NO_CREDENTIAL"
STATUS_UNAUTHORIZED = "UNAUTHORIZED"
STATUS_FORBIDDEN = "FORBIDDEN"
STATUS_NOT_FOUND = "NOT_FOUND"
STATUS_UNREACHABLE = "UNREACHABLE"
# Bind-time verdicts about a pasted project link (``resolve_project``). Never stored as
# a poll status: a binding is only created once the link resolved.
STATUS_INVALID_LINK = "INVALID_LINK"
STATUS_OTHER_INSTANCE = "OTHER_INSTANCE"


class TicketSourceError(Exception):
    """A source answered, or failed to answer, in a way the caller must be told about.

    Provider-neutral: an adapter translates its own HTTP/transport failures into one
    of the ``STATUS_*`` words plus a self-contained operator sentence (what failed,
    for which project/server, and what fixes it), and the servicer maps the word to
    a gRPC status. Raised by the operations that return data (listing, ticket fetch,
    project resolution); ``probe`` returns the same pair as a
    :class:`TicketSourceStatus` instead, per its never-raises contract.
    """

    def __init__(self, status: str, message: str) -> None:
        self.status = status
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class TicketJournalEntry:
    """One entry in a ticket's change history (a Redmine journal).

    An entry may carry a comment (``notes``), a set of field changes, or both.
    ``changes`` are canonical ``"field: old -> new"`` lines; ``notes`` is the
    free-text comment (empty for pure field-change entries).
    """

    author: str
    notes: str
    changes: tuple[str, ...]
    created_on: datetime


@dataclass(frozen=True, slots=True)
class TicketRelation:
    """A relation between two tickets (Redmine relations / parent-child)."""

    kind: str  # "relates" | "blocks" | "parent" | "child" | ...
    target_external_id: str


@dataclass(frozen=True, slots=True)
class TicketAttachment:
    """A file attached to a ticket (a Redmine attachment).

    A display field, not part of the ``ticket_content_hash`` distillation
    trigger — an attachment appearing or disappearing must not force a re-distill.
    ``content_url`` is the source's direct download link (the UI links to it).
    """

    filename: str
    filesize: int
    content_url: str
    description: str = ""
    author: str = ""
    created_on: datetime | None = None


@dataclass(frozen=True, slots=True)
class TicketSummary:
    """A ticket in a source listing, with the fingerprint for change detection.

    ``fingerprint`` is the ``ticket_content_hash`` over the substantive body —
    the single source of truth the poll activity diffs against the stored
    ``ticket_record`` watermark.
    """

    external_id: str
    subject: str
    status: str
    tracker: str
    fingerprint: str
    updated_on: datetime
    web_url: str


@dataclass(frozen=True, slots=True)
class Ticket:
    """A ticket in full, normalised across providers."""

    external_id: str
    tracker: str
    subject: str
    description: str
    status: str
    priority: str
    assignee: str
    author: str
    web_url: str
    created_on: datetime | None
    updated_on: datetime | None
    journals: tuple[TicketJournalEntry, ...] = ()
    relations: tuple[TicketRelation, ...] = ()
    attachments: tuple[TicketAttachment, ...] = ()
    # Display metadata — carried through to the ``:Ticket`` node for the UI but
    # DELIBERATELY excluded from ``ticket_content_hash`` (see content_hash.py):
    # their drift must not force an LLM re-distillation.
    category: str = ""
    done_ratio: int = 0  # percent complete (0..100)
    estimated_hours: float = 0.0
    spent_hours: float = 0.0
    start_date: str = ""  # Redmine date-only string, e.g. "2026-07-07"
    due_date: str = ""  # Redmine date-only string, e.g. "2026-07-14"
    # How the TRACKER classifies this status, beside how it READS. A status name is chosen
    # by whoever configured the tracker, so «Проверка заказчиком» tells a reader nothing
    # decidable — and a model distilling that ticket guesses, indistinguishably from knowing.
    # ``status_id`` is stable across renames; ``status_is_closed`` is the tracker's own
    # answer to "is this finished".
    status_id: int = 0
    status_is_closed: bool = False
    # Where the ticket stands when the TRACKER says more than the closed bit (ADR-173):
    # "open" | "done" | "rejected", or "" when it says nothing beyond `status_is_closed`.
    # GitHub closes an issue as completed, not planned or duplicate — the last two are
    # closed and NOT done. Redmine leaves it empty: its statuses mean what the operator's
    # mapping says (ADR-112), and nothing in its payload says more.
    tracker_lifecycle: str = ""
    # ``ticket_content_hash`` over the normalised body — same value the listing
    # carries, recomputed so callers persist the watermark without re-hashing.
    fingerprint: str = ""


def journal_digest(entry: TicketJournalEntry) -> str:
    """Canonical one-line digest of a journal entry for ``ticket_content_hash``.

    One rule for every provider — the hash is compared across sweeps, and two spellings
    of one entry would read as a change that never happened. Order across entries is the
    caller's to keep: journals are a timeline.
    """
    return entry.notes.strip() + "|" + ";".join(entry.changes)


@dataclass(frozen=True, slots=True)
class TicketListing:
    """What one ``list_changed`` call read (ADR-174).

    ``scanned_through`` is the newest ``updated_on`` of anything the listing read, tickets
    or not — a GitHub listing carries pull requests, which are dropped — and ``None`` when
    it read nothing. A caller whose tickets all succeeded may move its cursor there.
    """

    tickets: list[TicketSummary]
    scanned_through: datetime | None = None


@dataclass(frozen=True, slots=True)
class AttachmentBytes:
    """The raw bytes of one fetched attachment plus how to serve it back — the
    gateway streams these to the browser so ticket images render inline."""

    data: bytes
    content_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class TicketSourceStatus:
    """Probe verdict — the "never raises, returns a vocabulary" contract, same
    shape as ``probe_sonarqube`` / docsource ``DocSourceStatus``.
    """

    # "OK" | "NO_CREDENTIAL" | "UNAUTHORIZED" | "FORBIDDEN" | "NOT_FOUND" |
    # "UNREACHABLE".
    status: str
    operational: bool
    message: str = ""


@dataclass(frozen=True, slots=True)
class ResolvedProject:
    """The canonical binding pair for a pasted project link.

    ``base_url`` is the API key's own server address (the one every poll uses), not
    the link's spelling of it; ``project_identifier`` is what the source reports for
    the project, not what the link happened to contain.
    """

    base_url: str
    project_identifier: str


class TicketAdapter(Protocol):
    """Ticket-system-neutral read operations backed by a concrete client.

    One adapter instance serves one authenticated user (their API key). Methods
    must be safe to call concurrently from a single asyncio loop; concrete
    implementations own their ``httpx.AsyncClient``.
    """

    provider: ClassVar[str]
    """The provider literal (e.g. ``"redmine"``). Declared as :class:`ClassVar`
    because concrete adapters assign it on the class, not per instance."""

    reading_version: ClassVar[int]
    """Which reading of the tracker this adapter is (ADR-173): raised whenever it starts to
    read something that changes a ticket it has already read — a new kind of journal
    entry, a field in the fingerprint. The servicer puts it on every listing and ticket;
    the sweep stores it with each record and reads again, a bounded slice per sweep, the
    records an older reading wrote. Without the raise, what the new reading sees reaches
    only tickets that change after it shipped. Held by
    ``tests/unit/test_ticketing_service/test_a_changed_reading_raises_its_version.py``."""

    async def probe(self, project_identifier: str) -> TicketSourceStatus:
        """Live connection probe. Never raises — every failure mode (bad key,
        forbidden, unreachable, missing project) comes back as a
        :class:`TicketSourceStatus`.
        """
        ...

    async def list_changed(
        self,
        project_identifier: str,
        since: datetime | None,
        *,
        limit: int = 0,
    ) -> TicketListing:
        """Tickets with source ``updated_on`` >= ``since`` (``None`` = full
        initial pull), oldest first, each carrying a cheap change marker.

        Bounded by ``limit`` (0 = none) under ADR-174's rule, implemented once in
        :mod:`ticketing_service.listing`. Raises :class:`TicketSourceError` when the
        source refuses or cannot be reached — a missing project is ``NOT_FOUND``,
        never an empty list.
        """
        ...

    async def get_ticket(self, external_id: str, project_identifier: str = "") -> Ticket | None:
        """Fetch one ticket in full (journals + relations), normalised.

        ``project_identifier`` is the binding's project, for a provider whose ids are
        unique only within one (GitHub); one whose ids are unique on the server
        ignores it. ``None`` if the ticket is gone (deleted / access revoked) — the
        caller marks the local record ``stale`` rather than erroring. Any other
        failure raises :class:`TicketSourceError`.
        """
        ...

    async def count_tickets(self, project_identifier: str, since: datetime | None) -> int | None:
        """How many tickets an import from ``since`` would bring (``None`` = the whole
        history) — one cheap question to the tracker, for choosing a horizon.

        ``None`` when the tracker could not say; never a zero standing in for "unknown".
        Never raises.
        """
        ...

    async def resolve_project(self, project_url: str) -> ResolvedProject:
        """Resolve a pasted link to any page of a project into its canonical binding.

        Refuses — :class:`TicketSourceError` — a link that is not a project link
        (``INVALID_LINK``), a link to another server than the key's
        (``OTHER_INSTANCE``, decided before any request), a project the key cannot
        see (``NOT_FOUND``), and a project whose tickets the key cannot list the way
        the poll will (``UNAUTHORIZED`` / ``FORBIDDEN``).
        """
        ...

    async def fetch_attachment(self, content_url: str) -> AttachmentBytes | None:
        """Fetch one attachment's bytes by its provider download URL (already
        validated by the caller against the ticket's own attachments — never an
        arbitrary URL). ``None`` if the attachment is gone / access revoked.
        """
        ...
