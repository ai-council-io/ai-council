"""`check_conventions_before_editing` answers within the client's cap, whole rules or none.

Measured on prod 2026-09-17: one call rendered **107 000 characters**. Only the rule BODIES were
ever budgeted; the per-path problem blocks (~3 200 characters a path) were charged to nobody, and
`procedures`, `warnings` and the examples were free too. A per-section budget is worth nothing
unless the SUM is bounded — this project has already recorded that sentence once, one layer down,
in the hook channel.

What the client does with an over-long result is the reason this is not cosmetic: it replaces the
whole thing with a single-line artifact that has no line boundaries to chunk on. The response does
not arrive shortened; it does not arrive.

## The three properties, and why each needs its own assertion

* **The sum fits.** Estimated in tokens, because tokens are what the client counts.
* **A rule is whole or it is a name.** `never-truncate-convention-text-when-delivering-it` is a
  MUST, and its sibling adds that the stand-in may not wear the rule's markings — so an omitted
  rule leaves the pool as `<unread_rule>`, an element no delivered rule uses.
* **A path is answered or it is named.** A path whose block did not fit goes whole into
  `<unchecked_paths>` with the call that fetches it. Silence would read as "there is nothing here",
  which is the reading this tool exists to prevent.

The fixtures are sized from the live payload rather than invented: 24 project rules totalling
~31.6 KB, 20 smells and 15 findings per path, and both scripts — the bodies this base actually
carries are half Russian, and Cyrillic costs about twice as many tokens per character.
"""

from __future__ import annotations

import re

import pytest
from mcp_server.tools.enforcement import _fmt_check
from mcp_server.tools.response_budget import RESPONSE_TOKEN_BUDGET, estimate_tokens

_EN = (
    "When a call's whole purpose is to answer whether something arrived, the answer must come "
    "from the component that actually delivers it, and it must travel back to the caller. A hop "
    "that merely accepted the request may not answer on the doer's behalf. "
)
_RU = (
    "Когда вызов существует ради ответа «дошло ли», отвечать обязан тот, кто доставляет, и ответ "
    "обязан вернуться к вызывающему. Промежуточный узел, лишь принявший запрос, отвечать за "
    "исполнителя не может. "
)


def _body(n: int, *, cyrillic: bool) -> str:
    """A rule body of roughly the live median, in one script or the other."""
    unit = _RU if cyrillic else _EN
    return (unit * 12)[: 1_200 + (n % 5) * 200]


def _rules(count: int, *, severity: str = "must", cyrillic: bool = False,
           prefix: str = "project") -> list[dict]:
    return [
        {"name": f"{prefix}-rule-{i}", "severity": severity,
         "description": _body(i, cyrillic=cyrillic)}
        for i in range(count)
    ]


def _payload(paths: int, *, cyrillic: bool = False) -> dict:
    """The live shape: project rules, per-path rules, 20 smells and 15 findings a path."""
    return {
        "project_conventions": _rules(24, cyrillic=cyrillic),
        "results": [
            {
                "path": f"services/svc-{p}/src/module_{p}/handler.py",
                "conventions": _rules(3, severity="should", cyrillic=cyrillic,
                                      prefix=f"path-{p}"),
                "recent_violations": [
                    {"type": f"smell_{s}", "severity": "medium"} for s in range(20)
                ],
                "findings": [
                    {"source": "sonarqube", "kind": f"python:S{1000 + f}",
                     "severity": "high", "line": 100 + f,
                     "message": "Refactor this function to reduce its Cognitive Complexity."}
                    for f in range(15)
                ],
                "positive_examples": [
                    {"fqn": f"proj::python_function/x.y.z_{e}", "score": 0.8,
                     "snippet": "def handler():\n    return 1\n"}
                    for e in range(3)
                ],
            }
            for p in range(paths)
        ],
    }


def _rendered_rule_names(out: str) -> set[str]:
    return set(re.findall(r'<(?:project_)?convention severity="[^"]*" name="([^"]+)"', out))


def _unread_names(out: str) -> set[str]:
    return set(re.findall(r'<unread_rule name="([^"]+)"', out))


def _shown_paths(out: str) -> set[str]:
    named = set(re.findall(r'<path file="([^"]+)"', out))
    for group in re.findall(r'<path_group files="([^"]+)"', out):
        named |= {p.strip() for p in group.split(",") if p.strip()}
    return named


def _unchecked_paths(out: str) -> set[str]:
    block = re.search(r"<unchecked_paths[^>]*>(.*?)</unchecked_paths>", out, re.S)
    if not block:
        return set()
    return set(re.findall(r'<unchecked path="([^"]+)"', block.group(1)))


# ---------------------------------------------------------------------------
# The control: the fixture must be big enough to overflow an unbudgeted renderer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("paths", [24, 54])
def test_the_fixture_would_overflow_if_nothing_bounded_it(paths: int) -> None:
    """Every assertion below is about staying under a cap, and a small fixture stays under it
    however broken the renderer is. This one has to be over the cap before any budget runs."""
    data = _payload(paths)
    raw = sum(
        estimate_tokens(c["description"]) for c in data["project_conventions"]
    ) + sum(
        estimate_tokens(c["description"])
        for r in data["results"] for c in r["conventions"]
    ) + sum(
        estimate_tokens(str(r)) for r in data["results"]
    )
    assert raw > RESPONSE_TOKEN_BUDGET, (
        f"the {paths}-path fixture is only {raw} estimated tokens — under the budget before "
        f"anything trims it, so it cannot tell a working budget from a missing one"
    )


# ---------------------------------------------------------------------------
# The sum fits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("paths", [24, 54])
@pytest.mark.parametrize("cyrillic", [False, True], ids=["latin", "cyrillic"])
def test_the_whole_response_fits_the_budget(paths: int, cyrillic: bool) -> None:
    out = _fmt_check(_payload(paths, cyrillic=cyrillic))

    assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET, (
        f"{estimate_tokens(out)} estimated tokens against a budget of {RESPONSE_TOKEN_BUDGET}. "
        f"The client replaces an over-long result with one unparseable line, taking the "
        f"bookkeeping about what was omitted with it"
    )


def test_a_small_request_is_rendered_whole_and_says_nothing_about_budgets(self=None) -> None:
    """The other control: the machinery must be invisible when nothing needed trimming."""
    data = {
        "project_conventions": _rules(2),
        "results": [
            {"path": "services/a/x.py", "conventions": _rules(1, prefix="path-0"),
             "recent_violations": [], "findings": [], "positive_examples": []},
        ],
    }

    out = _fmt_check(data)

    assert _unread_names(out) == set()
    assert "<unchecked_paths" not in out
    assert _shown_paths(out) == {"services/a/x.py"}
    assert len(_rendered_rule_names(out)) == 3


# ---------------------------------------------------------------------------
# Whole rules or names; answered paths or named ones
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("paths", [24, 54])
def test_every_rule_is_delivered_whole_or_named_as_unread(paths: int) -> None:
    data = _payload(paths)
    out = _fmt_check(data)

    everything = {c["name"] for c in data["project_conventions"]}
    everything |= {c["name"] for r in data["results"] for c in r["conventions"]}
    accounted = _rendered_rule_names(out) | _unread_names(out)

    # Naming is itself budgeted, so past a point the remainder is reported as a COUNT. A count
    # cannot be mistaken for a rule — which is what the stand-in rule asks — and it keeps the
    # accounting from being the thing that did not fit. What must hold is that the three
    # together account for EVERY rule: delivered, named, or counted.
    counted = sum(
        int(n) for n in re.findall(
            r"<omitted[^>]*>.*?<not_named count=\"(\d+)\"", out, re.S,
        )
    )
    assert len(accounted) + counted == len(everything), (
        f"{len(everything) - len(accounted) - counted} rules vanished without being named or "
        f"counted. An omission nobody can see reads as 'these are all the rules that apply'"
    )
    assert accounted <= everything
    for name in _rendered_rule_names(out):
        body = next(
            c["description"] for c in
            [*data["project_conventions"], *(c for r in data["results"] for c in r["conventions"])]
            if c["name"] == name
        )
        assert body in out, f"{name} was delivered clipped — the MUST is whole or not at all"


@pytest.mark.parametrize("paths", [24, 54])
def test_every_path_is_answered_or_named_as_unchecked(paths: int) -> None:
    data = _payload(paths)
    out = _fmt_check(data)

    asked = {r["path"] for r in data["results"]}
    accounted = _shown_paths(out) | _unchecked_paths(out)

    assert asked - accounted == set(), (
        f"{len(asked - accounted)} paths were dropped in silence. The caller named them and gets "
        f"no answer and no notice — which reads as 'nothing applies there'"
    )


def test_an_unchecked_path_carries_the_call_that_would_answer_it() -> None:
    out = _fmt_check(_payload(54))
    unchecked = _unchecked_paths(out)
    if not unchecked:
        pytest.skip("this stand's fixture fitted whole — nothing was deferred")

    # The whole block, opening tag included: the note lives on the tag, adjacent to the paths
    # it disclaims rather than in a header the reader met fifty lines earlier.
    block = re.search(r"<unchecked_paths.*?</unchecked_paths>", out, re.S)
    assert block is not None
    assert "check_conventions_before_editing" in block.group(0), (
        "a deferred path must carry the call that fetches it, or the deferral is a dead end"
    )
    assert "not delivered" in block.group(0).lower()


# ---------------------------------------------------------------------------
# Grouping and the problems section
# ---------------------------------------------------------------------------


def test_paths_with_the_same_rules_are_grouped_once() -> None:
    """Twelve paths under one rule set must not pay for twelve copies of the bookkeeping."""
    shared = _rules(2, severity="should", prefix="shared")
    data = {
        "project_conventions": [],
        "results": [
            {"path": f"services/a/mod_{i}.py", "conventions": shared,
             "recent_violations": [], "findings": [], "positive_examples": []}
            for i in range(12)
        ],
    }

    out = _fmt_check(data)

    assert "<path_group" in out
    assert _shown_paths(out) == {f"services/a/mod_{i}.py" for i in range(12)}


def test_the_problems_section_says_how_many_it_showed() -> None:
    out = _fmt_check(_payload(24))

    assert re.search(r'<problems shown="\d+" of="\d+"', out), (
        "problems are budgeted, so the count it showed and the count it had are different "
        "numbers — a reader told neither cannot know the list is partial"
    )


def test_the_problems_section_is_not_furniture() -> None:
    """Measured on the live stand 2026-09-18: `<problems shown="0" of="196">`.

    Rules are bought before problems and a real rulebook spends everything, so the section that
    tells an agent what is already wrong with the files it is about to edit showed NOTHING —
    while announcing that 196 such facts existed. A section that always reads zero is the
    "counter whose only producer is unreachable" shape: it is not observability, it is furniture.

    So problems get a reserved share, the same way the accounting and the path blocks do. The
    assertion is deliberately weak on the NUMBER — what must hold is that the section carries
    something when there is something to carry.
    """
    # The live rulebook, not the lighter fixture above: 54 rules of ~3 KB is what this project
    # actually carries, and it is what spends the whole budget before problems are reached. The
    # 24-rule fixture does NOT reproduce the defect — measured, which is why it is not used here.
    heavy = _payload(24)
    heavy["project_conventions"] = [
        {"name": f"heavy-rule-{i}", "severity": "must", "description": _body(i, cyrillic=False) * 2}
        for i in range(54)
    ]

    out = _fmt_check(heavy)

    shown = re.search(r'<problems shown="(\d+)" of="(\d+)"', out)
    assert shown is not None
    assert int(shown.group(2)) > 0, "the fixture must carry problems, or this asserts nothing"
    assert int(shown.group(1)) >= 20, (
        f"{shown.group(1)} of {shown.group(2)} problems delivered. The section announces that "
        f"facts exist and carries a token handful — measured live at 0 of 196, and 2 of 912 on "
        f"this fixture. A reserved share is what makes it an answer rather than a label"
    )


def test_a_path_with_no_rules_says_so_in_one_line() -> None:
    """An empty `<path_group>…</path_group>` costs two lines to say nothing.

    Measured live: three paths carrying no bound rule rendered an open tag and a close tag with
    nothing between them. The information — "this path is answered, and no rule is bound to it" —
    fits in the tag.
    """
    data = {
        "project_conventions": [],
        "results": [
            {"path": "a.py", "conventions": [], "recent_violations": [],
             "findings": [], "positive_examples": []},
        ],
    }

    out = _fmt_check(data)

    assert "</path>" not in out, "a path with no rules needs no closing tag"
    assert 'file="a.py"' in out
    assert _shown_paths(out) == {"a.py"}
