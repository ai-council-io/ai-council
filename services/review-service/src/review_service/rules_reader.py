"""The rule set a unit's fingerprint signs, read from graph-service.

This is the READER the two delivery-side fields were added for, and neither
exists without it. Until 2026-09-01 the road could not answer the question a
review runner has to ask:

    audience     `ConventionsForPathRequest` carried no field for it, so the
                 servicer had nothing to pass and delivery ALWAYS answered with
                 the authoring set. Not a refusal — a valid set, just the wrong
                 one, signed into every fingerprint as if it applied.
    content_hash the five delivering queries filter `audience` and the two that
                 projected the hash do not; the intersection was EMPTY. So the
                 first caller to assemble a rule set had nothing to put in
                 `RuleIdentity.content_hash`.

Both were measured and left open deliberately, on the rule that a field is added
together with the code that reads it. This module is that code.

## A partial set is refused, never trimmed

If any delivered rule arrives without a hash, this returns ``None`` for the whole
path rather than the rules it could read. `fingerprint` treats ``None`` as "the
rule set could not be READ" and produces an unusable fingerprint carrying the
reason, so the unit is re-reviewed instead of being scored against a subset.

Trimming would be the worse half of the same choice: a smaller set hashes to
something perfectly valid, the unit reads as covered, and nothing anywhere says
which rules were dropped. That is the shape AF-31 measured — 354 verdicts signed
`sha256("")` because one projection did not ask for a field.

## One read, two consumers: the identity AND the whole body

A rule reaches a unit twice over. Its IDENTITY (fqn plus content hash) is what the
fingerprint signs; its TEXT is what the prompt gives the model to judge against.
Both come out of the same delivered row, so both travel on :class:`DeliveredRule`
— reading the set twice, or carrying two parallel tuples, is how the pair drifts.

**The text is the body, never the name.** The project's `never-truncate-convention-
text-when-delivering-it` MUST binds every delivery surface, and a prompt builder is
one: a model handed `convention/no-smart-gateway` is being asked to judge against a
string it cannot read. A row whose body is empty therefore refuses the whole set,
on exactly the argument the missing-hash case uses — a set quietly short one rule
signs perfectly well and reviews against less than it claims.

## What it does NOT do

It does not decide which rules APPLY. Binding is the producer's job, and the
producer already answers per file — including project-scope rules, which reach
every file by construction, and rules bound through a parent chain. Re-deciding
that here would be a second implementation of the binding engine, keyed on
whatever this module happened to know.

It also asks about the unit's CURRENT path only. `lookup_paths()` carries the
previous name too, but that is for FINDING a stored result; the rules that apply
to a unit are the rules of the file as it is now. Signing a renamed file with its
old path's rules would make a rename look like a rule change.

## Paths travel in batches, answers stay per path (ADR-169)

Until 2026-09-26 this asked one `GetConventionsForPath` per file. Production,
2026-09-25: a 270-file review spent 23 minutes here before its first reviewer
call (`knowledge/note/051d7b472a7d44108d09078435d2c47b`). It now asks
`GetConventionsForPaths` with up to `RULES_READ_CHUNK` paths a call; the answer
names each rule once and, per path, which of them reach it
(`graph_service.domain.conventions.pack_rules_by_path`, the only producer of the
shape). Everything above still holds PER PATH: an unsignable rule refuses the
paths it reaches and no other, and a path the answer does not mention was not
read — it is never taken for a path with no rules.
"""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathsRequest,
    GraphServiceStub,
)

from review_service.domain.unit_identity import RuleIdentity

logger = logging.getLogger(__name__)

#: What this reader says it is. Not `"both"` — that is what a RULE may say, and
#: a reader is one thing or the other; the producer refuses the confusion by name.
REVIEW_READER = "review"

#: How many CONSECUTIVE failed calls end the fan-out.
#:
#: The loop runs at the speed of FAILURE, not of success: a healthy graph-service
#: answered in ~119 s per path while `ConnectionRefusedError` returns instantly, so
#: ten seconds of downtime cost a live run 1665 paths on 2026-09-09 — four orders
#: of magnitude more than an estimate based on the success rate predicts.
#:
#: Five rather than one because a single failure is ordinary (a slow call, one
#: timeout) and stopping on it would make the fan-out fragile in the opposite
#: direction. It is not tuned: nothing measured says five is better than three,
#: and the property that matters is that the number is BOUNDED and small. It
#: counts CALLS: a rule that cannot be signed makes its paths unreadable while
#: the peer answers perfectly well, and is not a reason to stop asking.
CONSECUTIVE_FAILURE_LIMIT = 5

#: How many paths one `GetConventionsForPaths` call names (ADR-169).
#:
#: The call's cost has a part that does not grow with it — one live evaluation per
#: entity-scope rule on the branch's overlay, whatever the number of paths — and a
#: part that does. A small chunk pays the first part again on every call; a large
#: one makes one failed call cost more paths and one call last longer under the
#: generic transport deadline (the stub's case 1: nothing in this path carries a
#: budget of its own). Measured at ten times big-crm on real Neo4j:
#: `tests/integration/test_rules_for_many_paths_neo4j.py`.
RULES_READ_CHUNK = 200


@dataclass(frozen=True)
class DeliveredRule:
    """One rule as this reader hands it on: what signs it, and what the model reads.

    Two consumers, one row. Splitting them into parallel tuples would let a set of
    N identities meet a set of N−1 texts with nothing to notice, which is the
    per-index version of the defect the whole-set refusal exists to prevent.
    """

    identity: RuleIdentity
    text: str
    #: The rule's name — what the reviewer copies into a finding's `rule`, and what the run
    #: matches that copy against (`domain.call_scope`). Empty on a row that carried none.
    name: str = ""


@dataclass(frozen=True)
class RuleSet:
    """The rules applying to one path, or the reason there is no answer.

    ``rules is None`` means the set could not be read — a failed call, or a rule
    delivered without its text. It is NOT the same as an empty tuple, which is an
    ordinary answer meaning no rule binds to this file, and which resolves into a
    perfectly good fingerprint.
    """

    path: str
    rules: tuple[DeliveredRule, ...] | None
    reason: str = ""

    @property
    def readable(self) -> bool:
        return self.rules is not None

    @functools.cached_property
    def identities(self) -> tuple[RuleIdentity, ...] | None:
        """What the fingerprint signs. ``None`` propagates "could not be read".

        Computed once per set: a run reads it for every unit it fingerprints and every call it
        names rules in, and a set can hold a rulebook (1 420 rules at ten times big-crm).
        """
        if self.rules is None:
            return None
        return tuple(rule.identity for rule in self.rules)

    @property
    def texts(self) -> tuple[str, ...]:
        """What the model is given to judge against — whole bodies, in order.

        Empty for an unreadable set as well as for a genuinely empty one, which is
        why a caller must branch on `readable` first: a prompt built from an
        unreadable set would review against nothing while looking like a review.
        """
        return () if self.rules is None else tuple(r.text for r in self.rules)


class ReviewRuleSetReader:
    """Reads the review-audience rules that apply to a unit's file.

    Takes a stub for the same reason the state reader and writer do: the service
    opens one channel for its lifetime, and a component opening its own would be
    a second place deciding the transport deadline.
    """

    def __init__(self, graph: GraphServiceStub) -> None:
        self._graph = graph

    async def rules_for(
        self,
        *,
        project_id: str,
        repo_id: str,
        branch: str,
        paths: Sequence[str],
    ) -> dict[str, RuleSet]:
        """The rule set of each path, keyed by path.

        ``branch`` and ``repo_id`` travel because a file that exists only on this
        line of development is not findable under the base FQN at all — asking
        without them is why a branch-only file gets none of its rules (ADR-061
        §9). A unit whose rules are missing is a unit that cannot be fingerprinted,
        so the branch is not an optimisation here.

        Each path is asked about once, in `RULES_READ_CHUNK`-sized calls, in the
        order given. Every path gets an answer — including the ones a stopped
        fan-out never asked about, which say so.
        """
        wanted = list(dict.fromkeys(paths))
        chunks = [
            wanted[start:start + RULES_READ_CHUNK]
            for start in range(0, len(wanted), RULES_READ_CHUNK)
        ]
        answers: dict[str, RuleSet] = {}
        consecutive = 0
        for number, chunk in enumerate(chunks, start=1):
            if consecutive >= CONSECUTIVE_FAILURE_LIMIT:
                for path in chunk:
                    answers[path] = RuleSet(
                        path=path, rules=None,
                        reason=(
                            f"the rules applying to {path} were not read: the reader "
                            f"gave up after {CONSECUTIVE_FAILURE_LIMIT} consecutive "
                            f"failed calls, before call {number} of {len(chunks)}"
                        ),
                    )
                continue
            read, call_failed = await self._chunk(
                project_id=project_id, repo_id=repo_id, branch=branch, paths=chunk,
            )
            answers.update(read)
            # CONSECUTIVE, not total: a peer failing every other call is alive,
            # and a total count would give up on it — losing paths to a
            # dependency that was answering, which is this defect reversed.
            consecutive = consecutive + 1 if call_failed else 0
        return answers

    async def _chunk(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> tuple[dict[str, RuleSet], bool]:
        """One call's answers, and whether the CALL failed (not whether a path did)."""
        request = ConventionsForPathsRequest(
            project_id=project_id,
            file_paths=paths,
            branch=branch,
            repo_id=repo_id,
            # WHO is asking. An empty value would mean an authoring reader and
            # would be answered with the authoring rulebook — valid, wrong, and
            # silent, which is why the producer treats this as a role rather
            # than as a rule's audience.
            reader_audience=REVIEW_READER,
        )
        try:
            response = await self._graph.get_conventions_for_paths(request)
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            logger.warning(
                "review rule sets unreadable for %d paths on %s", len(paths), branch,
                exc_info=True,
            )
            return _unread(paths, f"could not be read: {exc}"), True

        try:
            payload = json.loads(response.json_payload or "{}")
        except (TypeError, ValueError) as exc:
            return _unread(paths, f"arrived unreadable: {exc}"), True
        rules = payload.get("rules") if isinstance(payload, dict) else None
        by_path = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(rules, list) or not isinstance(by_path, dict):
            return _unread(paths, (
                "arrived in something other than the batch shape {rules, paths}; "
                "the delivery contract changed and signing this would sign nothing"
            )), True

        # Each distinct rule is judged ONCE and shared by every path it reaches.
        judged = [_judge(row) for row in rules]
        return {
            path: _set_of(path, by_path.get(path), judged) for path in paths
        }, False


def _unread(paths: Sequence[str], why: str) -> dict[str, RuleSet]:
    """Every path of a call that produced no answer, each with the cause."""
    return {
        path: RuleSet(path=path, rules=None, reason=f"the rules applying to {path} {why}")
        for path in paths
    }


def _judge(row: object) -> DeliveredRule | str:
    """A delivered row as the rule it signs and states, or why it can do neither."""
    if not isinstance(row, dict):
        return "a delivered rule is not an object"
    try:
        identity = RuleIdentity(
            fqn=str(row.get("fqn") or ""),
            content_hash=str(row.get("content_hash") or ""),
        )
    except ValueError as exc:
        return str(exc)
    # The BODY, and a missing one refuses the whole set for the same reason a
    # missing hash does. `description` is the rule's text; `name` is its address,
    # and a model handed an address is being asked to judge against a string it
    # cannot read — which the project's never-truncate MUST forbids on every
    # delivery surface.
    text = str(row.get("description") or "").strip()
    if not text:
        return (
            f"rule {identity.fqn} was delivered with no body — a name is not a "
            f"rule, and judging against one would review against nothing while "
            f"looking like a review"
        )
    return DeliveredRule(identity=identity, text=text, name=str(row.get("name") or "").strip())


def _set_of(
    path: str, refs: object, judged: Sequence[DeliveredRule | str],
) -> RuleSet:
    """The rule set of one path from its references into the call's rule list."""
    if refs is None:
        # The producer names every path it was asked about, an unreached one as
        # `[]`. Reading a missing path as empty would sign it as ruleless.
        return RuleSet(
            path=path, rules=None,
            reason=f"the answer did not mention {path}, so its rules were not read",
        )
    if not isinstance(refs, list):
        return RuleSet(
            path=path, rules=None,
            reason=(
                f"the rule set of {path} is not a list of references; the delivery "
                f"contract changed and signing this would sign nothing"
            ),
        )
    delivered: list[DeliveredRule] = []
    for ref in refs:
        index = ref[0] if isinstance(ref, list) and ref else None
        if not isinstance(index, int) or not 0 <= index < len(judged):
            return RuleSet(
                path=path, rules=None,
                reason=(
                    f"the answer for {path} names rule {index}, which it does not "
                    f"carry; the delivery contract changed"
                ),
            )
        rule = judged[index]
        if isinstance(rule, str):
            # The whole set, not this rule. A set missing one member hashes to a
            # valid fingerprint that says nothing about what is absent.
            logger.warning("a delivered rule could not be signed for %s: %s", path, rule)
            return RuleSet(
                path=path, rules=None,
                reason=(
                    f"a rule delivered for {path} cannot be signed, so this unit "
                    f"must be reviewed rather than reused: {rule}"
                ),
            )
        delivered.append(rule)
    return RuleSet(path=path, rules=tuple(delivered))
