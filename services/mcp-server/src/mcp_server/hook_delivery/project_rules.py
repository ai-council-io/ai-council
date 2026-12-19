"""The project's rules for one hook channel: the rulebook whole, or one turn of the rotation.

What it does NOT do: record anything, read the person's limits, or decide the channel. The caller
names the channel and its ceiling, and keeps the reader's window — the versions it holds, what its
prompts brought, where the rotation stands; the route reads the person's limits and applies them
here (`under_limits`, `person_limits.py`). It records the versions and the cursor this render
returns only once the text has reached the reader (ADR-205). The hooks have it rendered here
since HK-1.2 (`knowledge/decision/fa754e2de88f4a64bdbbf62319d6b518`); why each rule of the budget
exists is in
`knowledge/decision/577b3e05027249eb8b345b7f07a85e33` and the CD-3 note
`knowledge/note/bc4097a5ed8e4866893dc7346fc1fa93`.

A rule is delivered as name and body together or not at all; one undelivered is counted, never
named (`a-convention-arrives-whole-or-is-not-made-to-look-like-one`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field

from mcp_server.hook_delivery.person_limits import DeliveryFacts, DeliveryLimits

#: The channel's ceiling when the caller names none: hook stdout on UserPromptSubmit evicts near
#: 10 000 characters. The rulebook's deny channel carries far more, and its caller says so.
HOOK_DELIVERY_BUDGET_CHARS = 8_000

#: MUST before SHOULD before NOTE when the budget cannot hold them all.
_SEVERITY_ORDER = {"must": 0, "should": 1, "note": 2}

_UUID_PREFIX_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}::")

RULES_HEADER = "Project rules:"

#: Above the rules a window holding the rulebook does not hold at their version, so they are not
#: mistaken for a turn of the rotation: a rule the rulebook had no room for, one added since, or one
#: whose text changed — and that one REPLACES text the reader already holds under the same name.
CHANGED_HEADER = (
    "Project rules your rulebook did not carry, or that changed since it was delivered — each one "
    "whole, and each replaces any earlier text of the same rule:"
)

#: The words the rulebook uses for rules a prompt of this window already brought (CD-3).
ARRIVED_WITH_A_PROMPT = "arrived with a prompt earlier in this context window"

#: The person's channels this route renders for (`person_limits.CHANNELS`): every prompt's turn,
#: and the rulebook once per context window.
RULE_CHANNELS = ("rules_per_prompt", "rulebook_at_start")


@dataclass(frozen=True)
class RulesRequest:
    """What the caller knows and the server does not: its channel and its reader's window."""

    budget: int = HOOK_DELIVERY_BUDGET_CHARS
    #: Whose limit governs the render — the person's channel (`RULE_CHANNELS`).
    channel: str = "rules_per_prompt"
    #: The person's cap on this channel; ``None`` is the product default (no limit), ``0`` off.
    user_limit: int | None = None
    #: ``None``: not a rotation. ``""``: a rotation starting at the top; an FQN: starting there.
    cursor: str | None = None
    #: fqn → version the reader's window holds since its rulebook; ``None`` when it holds none.
    window: dict[str, str] | None = None
    #: fqn → version a prompt of this window already brought, before the rulebook.
    held: dict[str, str] = field(default_factory=dict)
    session_id: str = ""


@dataclass(frozen=True)
class RulesRender:
    """``text`` empty means nothing to say; ``versions`` / ``next_cursor`` ``None`` mean record nothing."""

    text: str
    versions: list[tuple[str, str]] | None
    next_cursor: str | None

    def to_wire(self) -> dict[str, object]:
        """The route's JSON answer: ``versions`` as ``[fqn, version]`` pairs, ``None`` kept."""
        return {
            "text": self.text,
            "next_cursor": self.next_cursor,
            "versions": None if self.versions is None else [list(row) for row in self.versions],
        }


_SILENT = RulesRender(text="", versions=None, next_cursor=None)


def request_from_wire(body: object) -> tuple[str, RulesRequest]:
    """The project and the request a hook's JSON body names; a malformed body raises, naming the field."""
    if not isinstance(body, dict):
        raise TypeError("the body must be a JSON object")
    project = str(body.get("project") or "").strip()
    if not project:
        raise ValueError("missing required field: project")
    budget = body.get("budget_chars", HOOK_DELIVERY_BUDGET_CHARS)
    if not _is_count(budget) or budget == 0:
        raise ValueError("budget_chars must be a positive integer")
    channel_name = body.get("channel")
    if channel_name not in RULE_CHANNELS:
        raise ValueError("channel must be one of " + ", ".join(RULE_CHANNELS))
    session_id = body.get("session_id", "")
    if not isinstance(session_id, str):
        raise ValueError("session_id must be a string or absent")
    cursor = body.get("cursor")
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError("cursor must be a string or absent")
    window = body.get("window")
    return project, RulesRequest(
        budget=budget, channel=str(channel_name), cursor=cursor,
        session_id=session_id.strip() if channel_name == "rules_per_prompt" else "",
        window=None if window is None else _record(window, "window"),
        held=_record(body.get("held") or {}, "held"),
    )


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _record(value: object, name: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ValueError(f"{name} must map rule FQNs to versions")
    return value


@dataclass(frozen=True)
class LimitedRules:
    """A request under the person's limits, and what the hook is told about them beside the render."""

    request: RulesRequest
    facts: DeliveryFacts

    @property
    def needs_rules(self) -> bool:
        """False when the person switched the channel off or spent the session's total: the render
        then says nothing whatever the rules are, so nobody needs to fetch them."""
        return self.request.user_limit != 0

    def answer(self, conventions: object) -> dict[str, object]:
        """The route's JSON answer: the render, the facts, and the cap the person's limits set here."""
        return {**render_project_rules(conventions, self.request).to_wire(), **self.facts.to_wire(),
                "person_limit_chars": self.request.user_limit}


def under_limits(request: RulesRequest, limits: DeliveryLimits, spent: int) -> LimitedRules:
    """``request`` as the person's ``limits`` leave it, after the session was handed ``spent`` characters."""
    return LimitedRules(
        request=dataclasses.replace(request, user_limit=limits.cap(request.channel, spent)),
        facts=limits.facts(spent),
    )


def render_project_rules(conventions: object, request: RulesRequest) -> RulesRender:
    """Render the rules ``conventions`` holds for the channel and the window ``request`` describes."""
    if not _is_rulebook(conventions) or request.user_limit == 0:
        return _SILENT
    ranked = _strongest_first(list(conventions))  # type: ignore[arg-type]
    budget = request.budget if request.user_limit is None else min(request.budget, request.user_limit)
    rotating = request.cursor is not None
    window = ranked[_start_index(ranked, request.cursor or ""):] if rotating else ranked
    changed, window, held = _what_the_window_lacks(ranked, window, request)
    plan = _Plan(ranked=ranked, held=held, user_limit=request.user_limit, rotating=rotating)
    reserved = _weight(RULES_HEADER) + _weight(plan.notice(ranked, len(ranked)))
    if changed:
        reserved += _weight(CHANGED_HEADER)
    if request.user_limit is not None and reserved > budget:
        return _SILENT  # not even the account of what was left out fits the person's limit
    admission = _Admission(budget=budget, reserved=reserved, hard=request.user_limit is not None)
    admission.run(changed, window)
    rulebook = request.window is None and not rotating
    text = plan.compose(admission, rulebook=rulebook)
    # The record is what the window HOLDS: the prompt channel brings what it lacks, and the end-of-turn
    # checklist counts what it has. A rule the rulebook had no room for is not in it.
    recorded = ([c for c in ranked if id(c) in held] + admission.admitted) if rulebook else admission.admitted
    next_cursor = admission.stopped_at if rotating and request.window is None else None
    return RulesRender(text=text, versions=_versions_of(recorded), next_cursor=next_cursor)


def _is_rulebook(conventions: object) -> bool:
    """An error body is valid JSON and is not a rulebook: `{"detail": ...}` must say nothing."""
    return (isinstance(conventions, list) and bool(conventions)
            and all(isinstance(c, dict) for c in conventions))


def _severity_rank(convention: dict) -> int:
    return _SEVERITY_ORDER.get(str(convention.get("severity", "should")).lower(), 9)


def _strongest_first(conventions: list[dict]) -> list[dict]:
    """Stable within a severity, so rules of equal weight keep the order the server chose."""
    return sorted(conventions, key=_severity_rank)


def _weight(line: str) -> int:
    """What one rendered line costs the channel: its CHARACTERS plus the newline."""
    return len(line) + 1


def _short_fqn(fqn: str) -> str:
    """Strip the project UUID prefix: 'uuid::convention/slug' -> 'convention/slug'."""
    return _UUID_PREFIX_RE.sub("", fqn) if fqn else ""


def _rule_line(convention: dict) -> str:
    """One rule as the agent reads it — whole body, never clipped."""
    sev = str(convention.get("severity", "should")).upper()
    desc = convention.get("description", "") or convention.get("name", "")
    fqn = _short_fqn(convention.get("fqn", ""))
    fqn_tag = f" ({fqn})" if fqn else ""
    return f"  [{sev}] {desc}{fqn_tag}"


def version_of(convention: dict) -> str:
    """A rule's version as the server signs it; from a server that sends none, a digest of
    exactly what the reader is shown."""
    signed = str(convention.get("content_hash") or "")
    if signed:
        return signed
    shown = json.dumps([convention.get("fqn", ""), convention.get("severity", ""),
                        convention.get("name", ""), convention.get("description", "")],
                       ensure_ascii=False)
    return "shown:" + hashlib.sha256(shown.encode("utf-8")).hexdigest()


def _versions_of(conventions: list[dict]) -> list[tuple[str, str]]:
    return [(str(c.get("fqn", "")), version_of(c)) for c in conventions if c.get("fqn")]


def _start_index(ranked: list[dict], cursor_fqn: str) -> int:
    """Where in the ranked list this turn begins: keyed by FQN, so a rulebook that gained or lost a
    rule between turns does not shift the cursor onto another rule. An unknown FQN is the top."""
    for i, c in enumerate(ranked):
        if cursor_fqn and str(c.get("fqn", "")) == cursor_fqn:
            return i
    return 0


def _what_the_window_lacks(
    ranked: list[dict], window: list[dict], request: RulesRequest,
) -> tuple[list[dict], list[dict], set[int]]:
    """`(changed, window, held)` — what this run may carry so that no rule enters a window twice (CD-3).

    A window holding the rulebook is owed only a rule it does not hold at its version, and no
    rotation. Before the rulebook, a rule a prompt of this window already brought is held, and
    neither the rotation nor the rulebook carries it again. `held` names the rules nobody may call
    omitted.
    """
    def at_version(c: dict, record: dict[str, str]) -> bool:
        return record.get(str(c.get("fqn", ""))) == version_of(c)

    if request.window is not None:
        held = {id(c) for c in ranked if at_version(c, request.window)}
        return [c for c in ranked if id(c) not in held], [], held
    held = {id(c) for c in ranked if at_version(c, request.held)}
    return [], [c for c in window if id(c) not in held], held


class _Admission:
    """Which rules this turn carries: one policy for the rules new to the window and the rotation."""

    def __init__(self, *, budget: int, reserved: int, hard: bool) -> None:
        self.budget, self.reserved, self.hard = budget, reserved, hard
        self.spent = reserved
        self.admitted: list[dict] = []
        self.skipped: list[dict] = []
        self.fresh: set[int] = set()
        self.stopped_at = ""

    def verdict(self, c: dict) -> str:
        """`admit`, `skip` (can never fit the person's limit) or `stop` (does not fit THIS turn).

        Without a person's limit the FIRST rule of a turn is admitted whatever it costs: a rule
        too large to sit beside anything else would otherwise be starved at the cursor for ever.
        """
        delta = _weight(_rule_line(c))
        if self.hard and self.reserved + delta > self.budget:
            return "skip"
        if (self.hard or self.admitted) and self.spent + delta > self.budget:
            return "stop"
        self.spent += delta
        self.admitted.append(c)
        return "admit"

    def run(self, changed: list[dict], window: list[dict]) -> None:
        for c in changed:
            verdict = self.verdict(c)
            if verdict == "skip":
                self.skipped.append(c)
            elif verdict == "stop":
                break
        self.fresh = {id(c) for c in self.admitted}
        for c in window:
            if id(c) in self.fresh:
                continue
            verdict = self.verdict(c)
            if verdict == "skip":
                self.skipped.append(c)
            elif verdict == "stop":
                self.stopped_at = str(c.get("fqn", ""))
                break


@dataclass(frozen=True)
class _Plan:
    """The text around the admitted rules: headers, the account of what was left out."""

    ranked: list[dict]
    held: set[int]
    user_limit: int | None
    rotating: bool

    def notice(self, omitted: list[dict], skipped: int) -> str:
        if self.user_limit is not None:
            return _limit_notice(omitted, skipped, self.user_limit, rotating=self.rotating)
        return _omission_notice(omitted, rotating=self.rotating)

    def compose(self, admission: _Admission, *, rulebook: bool) -> str:
        """Presented strongest-first wherever the window opened; nothing to say is said as nothing."""
        new_to_window, rotated, omitted = self._split(admission)
        out = [CHANGED_HEADER, *map(_rule_line, _strongest_first(new_to_window))] if new_to_window else []
        if rotated or omitted:
            out += [RULES_HEADER, *map(_rule_line, _strongest_first(rotated))]
        if omitted:
            out.append(self._omitted_line(admission, omitted))
        if rulebook and self.held:
            out.append(_held_by_prompt_line(len(self.held)))
        return "\n".join(out)

    def _split(self, admission: _Admission) -> tuple[list[dict], list[dict], list[dict]]:
        """The admitted rules new to the window, the admitted turn of the rotation, and what was left out."""
        new_to_window = [c for c in admission.admitted if id(c) in admission.fresh]
        rotated = [c for c in admission.admitted if id(c) not in admission.fresh]
        delivered = {id(c) for c in admission.admitted}
        omitted = [c for c in self.ranked if id(c) not in delivered and id(c) not in self.held]
        return new_to_window, rotated, omitted

    def _omitted_line(self, admission: _Admission, omitted: list[dict]) -> str:
        too_large = {id(c) for c in admission.skipped}
        return self.notice(omitted, sum(1 for c in omitted if id(c) in too_large))

def _musts(rules: list[dict]) -> int:
    return sum(1 for c in rules if str(c.get("severity", "")).lower() == "must")


def _omission_notice(omitted: list[dict], *, rotating: bool) -> str:
    """One line for everything that did not fit — a count, never a roster. With rotation the
    undelivered rules have a turn number, and the sentence says "not yet" rather than "not"."""
    if rotating:
        return (
            f"  !! {len(omitted)} more project rules were not delivered on THIS turn "
            f"({_musts(omitted)} of them MUST) — they arrive on a later turn: this channel rotates "
            f"through the whole rulebook, whole bodies, a few per turn. Their names are "
            f"deliberately not listed: a name is not a rule, and acting on one is acting "
            f"on nothing. Need one now: list_conventions()."
        )
    return (
        f"  !! {len(omitted)} more project rules exist and were NOT delivered "
        f"({_musts(omitted)} of them MUST). Their names are deliberately not listed: a name is not a "
        f"rule, and acting on one is acting on nothing. If anything outside the rules above "
        f"could bear on what you are doing, read the rulebook with list_conventions()."
    )


def _limit_notice(omitted: list[dict], skipped: int, limit: int, *, rotating: bool) -> str:
    """The notice when a PERSON's limit, not the channel, decided what was left out: it names the
    cause and where it is set, because the remedy differs from a full channel's."""
    later = " They rotate in on later turns while the limits allow." if rotating else ""
    never = (
        f" {skipped} of them are larger than that and will not arrive on this channel."
        if skipped else ""
    )
    return (
        f"  !! {len(omitted)} more project rules ({_musts(omitted)} MUST) were not delivered: your "
        f"Context delivery limits (Profile) leave {limit} chars here.{later}{never} "
        f"Names are not listed. Read them with list_conventions()."
    )


def _held_by_prompt_line(count: int) -> str:
    """Where the rulebook leaves out what a prompt of this window brought: a count, never a name."""
    return (f"  {count} of the project's rules {ARRIVED_WITH_A_PROMPT} and are not repeated here; "
            "with the rules above they are the whole rulebook.")
