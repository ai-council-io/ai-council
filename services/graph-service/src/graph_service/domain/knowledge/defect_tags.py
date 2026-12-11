"""The one check of a defect entry's tags (ADR-234, decision 8): every write road that sets an entry's tags asks it.

An entry tagged ``defect`` carries, after the write, exactly one tag of each group: a status from
``STATUSES``, a severity from ``SEVERITIES``, and a component ``defect-component-<slug>`` — and no tag
that says a status in another vocabulary (``RETIRED_STATUS_TAGS``), since two statuses can disagree. The component
is checked by its form only — whether the slug names one of the project's architecture groups does not
block a write (ADR-234, amendment of 2026-12-04): code outside every group, a project not analysed yet,
and a repository-qualified slug are all honest components.

The title is judged too (ADR-234, decision 4: it names the symptom, never the status), but only when the
write makes the entry a defect or changes its title: a status change, which keeps the title, never
trips over an old one. What counts as a status in a title is narrow and measured on the register's
titles (``title_status``): a ``[…]`` holding a status word or a date, a ``(…)`` opening with a status
word that is written in capitals or followed by a date, and a status word in capitals at either end.
A symptom that merely contains "fixed" passes. Blind spot: a status written as prose ("— fixed on
the branch") passes, and so does a defect that is also a program item (it carries a ``status-*`` tag of
the programs' vocabulary, whose titles carry their status by the programs' own rules).

What it does NOT judge: the body (proof on ``fixed`` is the defect convention's business),
an entry without ``defect`` (an ``incident`` carries no status), and an entry no write touches — old
entries keep their tags and title until their next write. Import is not asked: it replays an entry as it stood
in the source project, and a refusal stops the whole import run
(``rag_service.import_project_knowledge._import_one``) — the gate that holds the roads names it.

No second copy of this rule lives in the gateway, MCP or UI: they show this refusal's sentence.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, NamedTuple

from ai_council_shared.program_status import STATUS_TAGS

DEFECT_TAG = "defect"
STATUS_PREFIX = "defect-status-"
SEVERITY_PREFIX = "defect-severity-"
COMPONENT_PREFIX = "defect-component-"

STATUSES = ("open", "in-progress", "fixed", "wontfix", "duplicate")
SEVERITIES = ("blocker", "major", "minor")
_COMPONENT_FORM = re.compile(r"defect-component-[a-z0-9]+(?:-[a-z0-9]+)*")

#: Tags that said a defect's status before the register, compared without case. A program tracker's
#: ``status-*`` (``PROGRAM_STATUS_TAGS``) is deliberately absent: an item of a program may also be a defect,
#: and its program status is the programs' vocabulary, not a second defect status.
RETIRED_STATUS_TAGS = frozenset({
    "fixed", "open", "open-defect", "closed", "resolved", "reopened", "not-fixed", "not-confirmed",
    "deferred", "wontfix", "wont-fix", "status-fixed", "verified", "historical",
    "починено", "исправлено", "исправлен", "закрыто", "открыто",
})
_RETIRED_STATUS_PREFIXES = ("fixed-", "wont-fix-", "wontfix-", "not-fixed-")

#: The marker of this refusal in the servicer's table (`rpc_replies._REFUSAL_STATUS`): the writer fixes
#: it by sending the tags, so it travels as INVALID_ARGUMENT.
INVALID_DEFECT_TAGS = "defect_tags"

_EXAMPLE = "defect, defect-status-open, defect-severity-minor, defect-component-graph-service"

#: A program tracker's own status tags (ADR-236, decision 1). An entry carrying one is a program item, and its
#: title keeps its program status by the programs' rules — the title check passes it.
PROGRAM_STATUS_TAGS = STATUS_TAGS

#: Words that say a status, compared without case; derived from the register's titles of 2026-12-04.
_STATUS_WORDS = (
    "fixed", "resolved", "closed", "done", "wontfix", "won't fix", "wont fix", "withdrawn", "deferred",
    "verified", "reopened", "open", "in progress", "in-progress", "duplicate",
    "исправлено", "исправлена", "исправлен", "починено", "починена", "починен", "закрыто", "закрыта",
    "закрыт", "снято", "снята", "снят", "сделано", "решено", "решён", "решен", "отложено", "открыто",
    "открыт", "выкачено", "в работе", "не чинится",
)
_STATUS = r"(?:" + "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in _STATUS_WORDS) + r")"
_WORD_END = r"(?![\w-])"
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_SQUARE = re.compile(r"\[([^\[\]]*)\]")
_ROUND = re.compile(r"\(([^()]*)\)")
_OPENS_WITH_STATUS = re.compile(r"\s*" + _STATUS + _WORD_END, re.IGNORECASE)
_HOLDS_STATUS = re.compile(r"(?<![\w-])" + _STATUS + _WORD_END, re.IGNORECASE)
_CAPITAL_STATUS = re.compile(r"(?<![\w-])(" + _STATUS + r")" + _WORD_END, re.IGNORECASE)


class StoredEntry(NamedTuple):
    """What an existing entry carried before the write: its title and tags."""

    title: str
    tags: tuple[str, ...]


def _in_capitals(word: str) -> bool:
    return word.upper() == word and word.lower() != word


def title_status(title: str) -> str:
    """The piece of ``title`` that says a status, or ``""`` when it names only a symptom."""
    for bracket in _SQUARE.finditer(title):
        inner = bracket.group(1)
        if _HOLDS_STATUS.search(inner) or _DATE.search(inner):
            return bracket.group(0)
    for paren in _ROUND.finditer(title):
        opening = _OPENS_WITH_STATUS.match(paren.group(1))
        if opening and (_in_capitals(opening.group(0).strip()) or _DATE.search(paren.group(1))):
            return paren.group(0)
    words = list(_CAPITAL_STATUS.finditer(title))
    stripped = title.strip()
    for word in words[:1] + words[-1:]:
        at_start = stripped.startswith(word.group(1))
        at_end = stripped.endswith(word.group(1))
        if (at_start or at_end) and _in_capitals(word.group(1)):
            return word.group(1)
    return ""


def _title_judged(title: str, held: list[str], stored: StoredEntry | None) -> bool:
    if PROGRAM_STATUS_TAGS.intersection(held):
        return False
    return stored is None or DEFECT_TAG not in stored.tags or stored.title != title


def _title_problem(title: str | None, held: list[str], stored: StoredEntry | None) -> str:
    if title is None or not _title_judged(title, held, stored):
        return ""
    said = title_status(title)
    if not said:
        return ""
    return (
        f"the title says a status ({said}) — remove it: a defect's title names its symptom and does not "
        f"change when its {STATUS_PREFIX}* tag does"
    )


def _named(prefix: str, values: Iterable[str]) -> str:
    return ", ".join(f"{prefix}{value}" for value in values)


def _group_problem(group: str, found: list[str], allowed: tuple[str, ...], prefix: str) -> str:
    if not found:
        return f"no {group} tag — add one of {_named(prefix, allowed)}"
    if len(found) > 1:
        return f"{len(found)} {group} tags ({', '.join(found)}) — keep exactly one"
    if found[0].removeprefix(prefix) not in allowed:
        return f"{found[0]} is not a {group} — use one of {_named(prefix, allowed)}"
    return ""


def _component_problem(found: list[str]) -> str:
    if not found:
        return (
            "no component tag — add defect-component-<slug>: the project's architecture group the code "
            "belongs to, with _ written as -, or the first segment of its path when it is in no group"
        )
    if len(found) > 1:
        return f"{len(found)} component tags ({', '.join(found)}) — keep exactly one"
    if not _COMPONENT_FORM.fullmatch(found[0]):
        return f"{found[0]} is not a component tag — write defect-component-<slug> in lowercase letters, digits and -"
    return ""


def _is_retired_status(tag: str) -> bool:
    folded = tag.casefold()
    return folded in RETIRED_STATUS_TAGS or folded.startswith(_RETIRED_STATUS_PREFIXES)


def _retired_status_problem(held: list[str]) -> str:
    retired = [tag for tag in held if _is_retired_status(tag)]
    if not retired:
        return ""
    says = " says" if len(retired) == 1 else " say"
    return (
        f"{', '.join(retired)}{says} a status outside the register's vocabulary — remove "
        f"{'it' if len(retired) == 1 else 'them'}: the status is the one {STATUS_PREFIX}* tag"
    )


def defect_tag_problems(
    tags: Iterable[str], *, title: str | None = None, stored: StoredEntry | None = None,
) -> list[str]:
    """What a defect entry's tags lack or carry twice, and the status its title says; empty when it is whole or
    no defect. ``title`` is the title after the write (None: not judged), ``stored`` the entry before it (None:
    a new entry).
    """
    held = list(dict.fromkeys(str(tag) for tag in tags))
    if DEFECT_TAG not in held:
        return []
    problems = [
        _group_problem("status", [t for t in held if t.startswith(STATUS_PREFIX)], STATUSES, STATUS_PREFIX),
        _group_problem(
            "severity", [t for t in held if t.startswith(SEVERITY_PREFIX)], SEVERITIES, SEVERITY_PREFIX,
        ),
        _component_problem([t for t in held if t.startswith(COMPONENT_PREFIX)]),
        _retired_status_problem(held),
        _title_problem(title, held, stored),
    ]
    return [problem for problem in problems if problem]


#: Open in the register's counts (ADR-234, decision 7): in-progress is open too.
ACTIVE_STATUSES = ("open", "in-progress")
#: The keys of the register's counts: every value of a group, then an entry with none and one with several.
STATUS_COUNT_KEYS = (*STATUSES, "none", "several")
SEVERITY_COUNT_KEYS = (*SEVERITIES, "none", "several")


def group_label(tags: Iterable[str], prefix: str) -> str:
    """The one value of a group (``prefix`` stripped), ``none`` when the entry has none, ``several`` when more."""
    values = list(dict.fromkeys(str(t).removeprefix(prefix) for t in tags if str(t).startswith(prefix)))
    if len(values) > 1:
        return "several"
    return values[0] if values else "none"


def register_counts(tag_lists: Iterable[Iterable[str]]) -> dict[str, Any]:
    """The defect register's counts over the tag lists of the entries a reader sees (ADR-234, decisions 7 and 10).

    The one place they are counted: `list_defects`, the project tile and the Defects page read them from
    `GetDefectRegister`. ``total`` counts every list carrying ``defect``; ``by_status`` each status, an entry with no
    status tag (``none``) and one with several; ``open_by_severity`` the same over open and in-progress entries.

    Blind spot: a single status tag outside ``STATUSES`` is in ``total`` and in no status count. The write check
    refuses one, so only an entry no write has touched since the register began can carry it.
    """
    total = 0
    by_status: dict[str, int] = dict.fromkeys(STATUS_COUNT_KEYS, 0)
    open_by_severity: dict[str, int] = dict.fromkeys(SEVERITY_COUNT_KEYS, 0)
    for tags in tag_lists:
        held = [str(t) for t in tags]
        if DEFECT_TAG not in held:
            continue
        total += 1
        status = group_label(held, STATUS_PREFIX)
        if status in by_status:
            by_status[status] += 1
        if status in ACTIVE_STATUSES:
            open_by_severity[group_label(held, SEVERITY_PREFIX)] += 1
    return {"total": total, "by_status": by_status, "open_by_severity": open_by_severity}


def defect_tags_refusal(
    tags: Iterable[str] | None, fqn: str = "", *, title: str | None = None, stored: StoredEntry | None = None,
) -> dict[str, Any] | None:
    """The refusal of a write leaving a ``defect`` entry without one tag of each group, or with a status in its
    title; None when it may be written.

    ``tags`` and ``title`` are what the write sends; None keeps the stored ones. ``stored`` is the entry before
    the write, None for a new one — whose title, when none is sent either, is not judged.
    """
    if tags is None:
        tags = stored.tags if stored is not None else ()
    if title is None and stored is not None:
        title = stored.title
    problems = defect_tag_problems(tags, title=title, stored=stored)
    if not problems:
        return None
    return {
        "error": (
            "An entry tagged defect carries exactly one status, one severity and one component tag, "
            "and no status in another vocabulary or in its title: "
            + "; ".join(problems)
            + f". Send the whole tag list, for example: {_EXAMPLE}."
        ),
        "invalid": INVALID_DEFECT_TAGS,
        "fqn": fqn,
    }
