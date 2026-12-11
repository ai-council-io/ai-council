"""A line's journal of the tips the server observed (ADR-233, BR-D2).

Whether a knowledge entry was written before or after a branch was cut is decided by the server's order of
observations, never by a clock — not the developer's, not the server's. Every tip the one writer of a tip
(``branches.UPSERT_BRANCHES``) is told that the node does not already hold is an OBSERVATION: numbered one
more than the last (``seq``), kept as a ``:LineTip`` beside the branch, and mirrored on the node as its last
(``tip_seq``, ``tip_epoch``).

The pieces below are spliced into that one statement rather than run beside it: the tip they number is the
tip it writes, in the same transaction, so no reader sees a tip without its number.

What it does NOT do:
- It does not decide visibility; it only numbers. Readers come with BR-3.3.
- It does not prove a move forward: the branch sweep judges ``tip_move`` with git. A move git PROVED is not
  forward (``rewritten``, a force-push) and a new incarnation open a new ``epoch``; a move git could not
  judge (``unknown`` — a shallow clone cannot prove a negative) keeps the epoch and says so on the
  observation (``move``), so a reader of the journal can treat it as a boundary of its own.
- A node with no number yet observes the tip it already holds — a branch written before the journal: that
  first observation holds all history before the release, which is what keeps old knowledge visible to
  descendants. Its ``observed_at`` is the release's moment, not the tip's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ai_council_shared.branch_vocabulary import TIP_MOVE_REWRITTEN
from ai_council_shared.graph_labels import base_entity_mark

__all__ = ["JOURNAL_PARAMS", "LINE_TIP_LABEL", "NUMBER_THE_TIP", "RECORD_THE_OBSERVATION", "unnumbered"]

#: One observation of a line's tip, written only through ``RECORD_THE_OBSERVATION``.
LINE_TIP_LABEL = "LineTip"

#: Spliced right after ``reborn`` is read, before any SET: ``observes`` compares the row's tip with the tip
#: the node holds, and ``SET b.tip_sha`` overwrites it later in the statement.
NUMBER_THE_TIP = """
WITH b, row, reborn,
     row.tip_sha <> '' AND (reborn OR b.tip_seq IS NULL OR row.tip_sha <> coalesce(b.tip_sha, '')) AS observes
WITH b, row, reborn, observes, coalesce(b.tip_seq, 0) + 1 AS next_seq,
     CASE WHEN b.tip_epoch IS NULL THEN 1
          WHEN reborn OR coalesce(row.tip_move, '') = $rewritten THEN b.tip_epoch + 1
          ELSE b.tip_epoch END AS next_epoch
"""

#: Spliced after the node's own SETs: the number on the node and the observation beside it.
#: bare-write: a fragment never run alone — spliced into branches.UPSERT_BRANCHES, whose blocks name LINE_TIP_LABEL
RECORD_THE_OBSERVATION = """
SET b.tip_seq = CASE WHEN observes THEN next_seq ELSE b.tip_seq END
SET b.tip_epoch = CASE WHEN observes THEN next_epoch ELSE b.tip_epoch END
FOREACH (observation IN CASE WHEN observes THEN [1] ELSE [] END |
  CREATE (b)-[:OBSERVED_TIP]->(t:LineTip {
    fqn: row.fqn + '@' + toString(next_seq), project_id: row.props.project_id, branch_fqn: row.fqn,
    seq: next_seq, sha: row.tip_sha, epoch: next_epoch, move: coalesce(row.tip_move, ''),
    observed_at: datetime()
  })
  SET t:Entity
  """ + base_entity_mark("t") + """
)
"""

#: The parameters the two pieces read.
JOURNAL_PARAMS = {"rewritten": TIP_MOVE_REWRITTEN}


def unnumbered(existing: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Would the statement number this row's tip although nothing else about the branch moved? A node
    that holds no number yet and a row that knows the tip: the first observation after the release."""
    return bool(row.get("tip_sha")) and existing.get("tip_seq") is None
