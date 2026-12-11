"""A person's "not an issue" on one finding of one change (ADR-162).

**What it does NOT do, first, because each limit follows from the design:**

* **It does not follow a finding the reviewer re-worded.** A mark is keyed by the
  finding's fingerprint, and the fingerprint is the finding's kind, category and
  quoted code (`domain/authored.py`). A re-raise in other words is a NEW finding and
  arrives unmarked. The old mark is then read back as UNMATCHED — reported beside the
  review rather than dropped — so the person sees that the reviewer may be saying the
  same thing again.
* **It does not reach beyond its change.** The key is the line's overlay scope, so a
  mark on one branch (or the merge request built from it) says nothing about the same
  finding on another. The owner chose that scope (2026-09-24): "not an issue HERE".
* **It does not touch what is already in a merge request.** A published note stays on
  the forge; the mark only decides what Council counts and offers from now on.

## Why it is not a property of the finding

The `:Finding` node does not live long. `RETIRE_SUPERSEDED_FINDINGS` removes it
when its unit is judged again (every push re-judges every changed unit), the overlay
prune removes it when its file stops differing from the base, and a vanished branch
takes its whole overlay. A mark stored ON the node would vanish with the next push
and the person would be asked the same question again. Stored BESIDE it — a
`:ReviewDismissal` node in the project's base scope, keyed by (line, fingerprint) —
it outlives the node and applies again the moment the same finding is raised again.
The design asked for exactly this shape (review design, block B5, finding lifecycle — knowledge
base `knowledge/decision/bbaf9364acc942af9e1fc187fab79ec9`: "a node keyed by the fingerprint, not a
property on the finding").

The snapshot (title, category, severity, place) is what makes an unmatched mark
readable: once the reviewer stops raising the finding, the mark is the only
description of what was marked.
"""

from __future__ import annotations

from dataclasses import dataclass

from ai_council_shared.severity import Severity


@dataclass(frozen=True)
class Dismissal:
    """One mark, as stored.

    ``dismissed_by`` is the user id — the identity; ``dismissed_by_name`` is what the
    person was signed in as at the time, which is what a teammate reads. Both are
    kept because an id alone names nobody on a screen, and a name alone cannot tell
    a viewer "this was you".

    ``dismissed_at`` is ISO-8601 UTC, EMPTY when not recorded — rendered as absence,
    never as "just now".
    """

    fingerprint: str
    dismissed_by: str
    dismissed_by_name: str
    dismissed_at: str = ""
    title: str = ""
    category: str = ""
    severity: Severity | None = None
    file_path: str = ""
    line: int | None = None
