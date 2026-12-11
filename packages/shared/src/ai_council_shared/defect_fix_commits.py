"""Which defects a commit message says it fixes, and the time a search for such commits may take (ADR-234, DF-7.5).

A defect's link to the commit that fixed it is COMPUTED from git on every read and never written into the entry:
the convention `knowledge-entries-do-not-record-commit-or-deployment-status` forbids a commit in an entry, and a
commit found by git cannot go stale the way a copied one does. The orchestrator owns the clones and reads them; this
module is shared only so that the phrase and the time budget have one definition for every layer.

What the phrase does NOT read: a defect named without the verb ("see 5f4bfb3d"), a full FQN instead of the short
id, an id glued to other hex ("5f4bfb3d9"), and a verb in another language. A commit that says it fixes a
defect is a claim by its author, not evidence: nothing here closes a defect.
"""

from __future__ import annotations

import re

#: ``Fix``, ``Fixes`` or ``Fixed``, an optional colon, then one or more short ids (8 lowercase hex characters, the
#: register's id — the first 8 characters of the FQN's hash) separated by commas, ``and`` or ``&``.
FIX_PHRASE = re.compile(
    r"\bfix(?:es|ed)?\b\s*:?\s+((?:[0-9a-f]{8}\b(?:\s*(?:,|&|\band\b)\s*)?)+)",
    re.IGNORECASE,
)

#: The same phrase as git's ``--grep`` reads it (POSIX extended, with ``-i``): a filter that lets git skip every
#: commit that cannot match, so only candidates cross the pipe. `defects_named_fixed` judges each candidate again.
GIT_GREP = r"fix(es|ed)?:?[[:space:]]+[0-9a-f]{8}"

_SHORT_ID = re.compile(r"[0-9a-f]{8}", re.IGNORECASE)

#: What one repository's ``git log`` may take, inside what is left of the activity's allowance (`bounded_timeout`).
FIX_COMMITS_GIT_SECONDS = 30

#: The activity's ``start_to_close``: one read of the project's repositories, then one ``git log`` per repository.
#: A project of three repositories that each spend the whole git allowance still finishes inside it. Kept below
#: the generic gRPC deadline (120 s), so the state-service read inside takes the default stub (budget case 1).
FIX_COMMITS_ACTIVITY_SECONDS = 100

#: How many commits one answer names at most; a branch that names more defects than this is reported as cut.
FIX_COMMITS_MAX = 200

#: How many characters of a commit's subject travel. With `FIX_COMMITS_MAX` this bounds the activity's result by
#: construction, well under Temporal's 2 MiB payload wall at ten times over.
FIX_SUBJECT_MAX = 200

#: How many short ids one search may name; the RPC refuses more, so the activity's input is bounded too.
FIX_IDS_MAX = 1000


def fix_commits_wait_seconds() -> float:
    """How long the RPC waits for the search: the activity's allowance plus a margin, so the activity's own
    timeout path answers first. The gateway derives its transport deadline from this same number."""
    return float(FIX_COMMITS_ACTIVITY_SECONDS + 30)


def defects_named_fixed(message: str) -> frozenset[str]:
    """The short ids a commit message says it fixes, lowercased; empty when it says none."""
    return frozenset(
        found.lower()
        for phrase in FIX_PHRASE.finditer(message)
        for found in _SHORT_ID.findall(phrase.group(1))
    )
