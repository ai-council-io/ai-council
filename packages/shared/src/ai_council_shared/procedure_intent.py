"""Deliver a procedure when the agent's INTENT matches it (AM-11.4).

A convention is a RULE; a procedure is an INSTRUCTION. The roadmap separates them on purpose,
and the difference decides how each is delivered.

A rule can bind to the files it governs. An instruction for "adding a gRPC method" is needed
BEFORE any of the files it will touch exist — bind it to paths and it arrives exactly when it
has stopped being useful. The convention system already reached this conclusion for
`scope=project` rules, which carry no binding conditions and report zero bound entities by
design, precisely so they reach an agent before the file exists.

So a procedure carries an applicability condition in prose, and delivery compares the stated
intent against it.

## The matcher is the enforcement heuristic, deliberately

Tokens of four characters or more, overlap counted — the same rule
`_harvest_context_tokens` already applies to conventions. The roadmap points at it explicitly,
and a second scoring rule beside the first would drift from it and leave nobody sure which one
decided a delivery.

Two shared tokens are required rather than one. One is enough for "adding", "this" or "code" to
deliver a deployment runbook to somebody renaming a variable — and a channel that delivers the
wrong instruction is worse than one that stays quiet, because it teaches the reader to skip
what arrives on it.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "MIN_INTENT_TOKEN_LEN",
    "MIN_SHARED_INTENT_TOKENS",
    "PROCEDURE_TYPE",
    "procedure_matches_intent",
]

#: The entry type this applies to. Procedures sit beside decision / diagram / note / changelog.
PROCEDURE_TYPE = "procedure"

#: Same length floor as the convention matcher. Below four characters a token is grammar, and
#: grammar matches everything.
MIN_INTENT_TOKEN_LEN = 4

#: How many tokens an intent and a procedure must share. Measured against all 816 live entry
#: titles, treating each as an applicability condition, for the intent "add a gRPC method to
#: graph-service":
#:
#:   threshold 1 → 69 matches   (noise: "adding", "method", "this" hit everything)
#:   threshold 2 → 10 matches   (a page a reader can actually scan)
#:   threshold 3 →  0 matches   (nothing would ever be delivered)
#:
#: So two is the measured choice, and three is the trap: a bar that never fires ships a feature
#: that cannot work, which this programme has already hit once in the AM-11.3 seed.
MIN_SHARED_INTENT_TOKENS = 2

_TOKEN_SPLIT = re.compile(r"[^a-zA-Z0-9]+")


def _tokens(text: str) -> set[str]:
    return {
        part for part in _TOKEN_SPLIT.split((text or "").lower())
        if len(part) >= MIN_INTENT_TOKEN_LEN
    }


def procedure_matches_intent(entry: dict[str, Any], intent: str) -> bool:
    """Whether this procedure should be delivered for ``intent``.

    Only entries of type ``procedure`` are matched this way. Intent delivery is the procedure's
    channel, not a second route into decisions and notes — those bind to code, and giving them
    an extra way in would make what an agent receives impossible to predict.

    An empty intent delivers nothing. Handing over every procedure when the caller said nothing
    about their intent would turn the channel into noise, which is what stops the next one being
    read.

    The condition is the ``applies_when`` prose plus the title: the field is where a procedure
    says when it applies, and the title usually says it too, so a procedure written before the
    field existed still reaches its reader.
    """
    if str(entry.get("type") or "") != PROCEDURE_TYPE:
        return False
    if not (intent or "").strip():
        return False

    condition = f"{entry.get('applies_when') or ''} {entry.get('title') or ''}"
    shared = _tokens(condition) & _tokens(intent)
    return len(shared) >= MIN_SHARED_INTENT_TOKENS
