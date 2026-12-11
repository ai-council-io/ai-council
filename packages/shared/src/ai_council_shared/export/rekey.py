"""FQN rekey transformation for canonical bundle import (T12.2.b, P12.2).

Per ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a`` §7 step 3, the importer rewrites every
FQN of the form ``<source_project_id>::<suffix>`` to
``<target_project_id>::<suffix>``.  This module is the pure-Python
boundary that does that — no infra, no gRPC, no graph mutations.
The result feeds directly into the orchestration handler (T12.2.c).

What rekey applies to
---------------------

* the record's own FQN — computed by the import dispatch with :func:`rekey_fqn`
  and passed as ``target_fqn``, while the record KEEPS its source FQN: that is
  the identity the conflict policy and the provenance stamp are both keyed on.
* every carried property the field registry declares ``Kind.FQN`` — today
  ``superseded_by_fqn``.  Enumerated from the registry rather than listed here,
  because a carried FQN that nobody remembered to rekey points at the source
  project and silently breaks (AF-28).

Bindings (``binding_target_fqns[]``) and documented entities
(``document_target_fqns[]``) are NOT rekeyed: the import re-derives them by
running the Rebind pass against the target project's own graph, which is the
only honest answer — a source-project entity FQN rewritten to the target's
prefix names a node that may not exist there at all.

There used to be a second entry point here, ``rekey_parsed_bundle``, which
rewrote a whole ``ParsedBundle`` in one pass.  It was correct, it was tested,
and no production code ever called it — the import has to work per record for
the identity reason above.  It was removed (AF-126) rather than kept "in case",
because it had already cost something: the first version of the rekey gate was
written against it and stayed green while the live path shipped an un-rekeyed
pointer into another project.  A tested function the product does not call is
not a spare — it is a place for a gate to pass without proving anything.

What rekey does NOT touch
-------------------------

* Envelope metadata (``source_project_id``, ``source_project_name``,
  authors[], counts, format_version).  These are traceability —
  the caller logs original source in the audit trail.
* Foreign FQNs.  A binding may target an entity that lives in a
  DIFFERENT project (shared library, cross-team convention sharing).
  Those FQNs do NOT start with ``<source_project_id>::`` and must
  remain stable across the import — spec §1.4: bindings are restored
  if the target FQN exists in the target project's graph; otherwise
  skipped.  Rewriting a foreign FQN would silently retarget the
  binding at a different entity.

Invariants
----------

* Pure function: input bundle is NOT mutated.  Callers may keep a
  reference to the pre-rekey form for audit-log payloads.
* Idempotent when ``source_project_id == target_project_id`` (re-import
  into source project — restore scenario).
"""

from __future__ import annotations

from ai_council_shared.export.fields import NodeField, fqn_fields


def rekey_carried_fqns(
    record: object,
    fields: tuple[NodeField, ...],
    source_project_id: str,
    target_project_id: str,
) -> dict[str, str]:
    """Rewrite every carried property that holds an FQN, by the registry.

    Returns the changed attributes only, ready for ``dataclasses.replace`` — the
    per-record form, because the import dispatch loop needs the record's SOURCE
    fqn as its identity (the conflict policy and the provenance stamp are both
    keyed on it) and so cannot take a whole-bundle pre-transform.

    ``superseded_by_fqn`` is the case that made this necessary, and it was found
    on the live stack rather than by this file's own gate: a retired convention
    arrived in the target project still naming its replacement in the SOURCE
    project — a rule the target cannot see, so a retirement it cannot explain.

    Derived from ``Kind.FQN`` rather than named here, because the next carried
    FQN would otherwise be forgotten exactly the way this one was: the seam has
    ten hops and nothing fails when one is skipped (AF-28).
    """
    return {
        f.attr: rekey_fqn(
            source_project_id, target_project_id, str(getattr(record, f.attr, "") or ""),
        )
        for f in fqn_fields(fields)
    }


def rekey_fqn(
    source_project_id: str, target_project_id: str, fqn: str,
) -> str:
    """Rewrite ``<source>::suffix`` to ``<target>::suffix``.

    FQNs not starting with ``<source_project_id>::`` (foreign or
    malformed) pass through unchanged — caller may rely on this for
    cross-project bindings.

    Only the FIRST ``::`` is the project-id boundary; suffixes may
    themselves contain ``::`` (nested namespaces, qualified
    convention paths).
    """
    if not source_project_id:
        raise ValueError("source_project_id must be non-empty")
    if not target_project_id:
        raise ValueError("target_project_id must be non-empty")
    prefix = f"{source_project_id}::"
    if not fqn.startswith(prefix):
        return fqn
    return f"{target_project_id}::{fqn[len(prefix):]}"


__all__ = ["rekey_carried_fqns", "rekey_fqn"]
