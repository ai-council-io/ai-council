"""A default convention is seeded into EVERY project, so it may only say what holds for every one.

What it does NOT see, first: it reads words, not meaning (`tests/shipped_text.py` names its blind
spots) — a rule about one project's domain written in generic words passes, and a path counts only
when this repository has it.

The criterion was paid for in this very file's YAML: a rule naming this repository's services, an
ADR and `http://sonarqube:9000` was put into `default_conventions.yml`, and the owner caught it
(`knowledge/decision/9b4e827d8c5145d5b450d5891075d004`). The rule may name Council's own surface —
its tools, the analyzer's findings — because every project's agent has it; it may not name this
project's stack, files or records, which another project's agent cannot run or open.

The second property is the channel. Project rules reach an agent through a hook whose turn holds
`HOOK_DELIVERY_BUDGET_CHARS`, whole bodies only, rotating (`knowledge/decision/fdddd8c6907b495e9bccbcb988644b5b`):
a body over half of it takes a turn alone, and a default does that in every project at once.
"""
from __future__ import annotations

import pytest
from ai_council_shared.default_conventions import load_default_conventions
from mcp_server.hook_delivery.project_rules import HOOK_DELIVERY_BUDGET_CHARS

from tests.shipped_text import (
    non_latin_letters_in,
    project_records_in,
    repository_paths_in,
    stack_tokens_in,
)

#: A default allowed to name this repository's paths, with the reason. Decided, not overlooked:
#: its SUBJECT — a Claude Code hook — is one every project's agent writes, and the examples are
#: this repository's (`knowledge/decision/9b4e827d8c5145d5b450d5891075d004`, "is the SUBJECT
#: universal, not are the examples local").
_MAY_NAME_THIS_REPOSITORY_S_PATHS = {
    "A hook is either injected or fire-and-forget, never half of each":
        "a Claude Code hook is written in every project; the reference files are Council's own",
}


def _defaults() -> dict[str, str]:
    return {dc.name: dc.description for dc in load_default_conventions()}


@pytest.mark.parametrize("name", sorted(_defaults()))
def test_a_default_names_no_project_s_stack_paths_or_records(name: str) -> None:
    text = _defaults()[name]
    paths = [] if name in _MAY_NAME_THIS_REPOSITORY_S_PATHS else repository_paths_in(text)
    found = {
        "stack": stack_tokens_in(text), "paths": paths, "records": project_records_in(text),
    }

    assert not any(found.values()), (
        f"`{name}` is seeded into every project and names {found} — a claim about ONE project. "
        "A rule about this repository is created for this project (create_convention), not shipped."
    )


def test_every_exemption_is_still_needed() -> None:
    defaults = _defaults()
    for name in _MAY_NAME_THIS_REPOSITORY_S_PATHS:
        assert name in defaults, f"exempted `{name}` is no longer a default — drop the exemption"
        assert repository_paths_in(defaults[name]), (
            f"`{name}` names no repository path any more — drop its exemption"
        )


def test_the_detector_sees_each_kind_and_passes_clean_text() -> None:
    assert stack_tokens_in("run `pytest -q` before you commit") == ["pytest"]
    assert repository_paths_in("timeouts live in `scripts/install-hooks.sh`") == [
        "scripts/install-hooks.sh",
    ]
    assert project_records_in("see ADR-062 and knowledge/note/" + "a" * 32) == [
        "ADR-062", "knowledge/note/" + "a" * 32,
    ]
    assert non_latin_letters_in("**Вопрос:** what next?") == sorted(set("Вопрос"))
    clean = "Log the original exception with its traceback; see `get_problems_of_kind`."
    assert (stack_tokens_in(clean), repository_paths_in(clean), project_records_in(clean)) == ([], [], [])
    assert non_latin_letters_in(clean + " A — B → C ≤ D, café…") == []


@pytest.mark.parametrize("name", sorted(_defaults()))
def test_a_default_is_written_in_english(name: str) -> None:
    # Conventions are written in English in every project: they are read beside the code, like
    # code text. The language people are spoken to in is one project's choice — a default that
    # carries it (a template with headings in the owner's language) is a claim about one project.
    letters = non_latin_letters_in(name + "\n" + _defaults()[name])

    assert not letters, (
        f"`{name}` is seeded into every project and carries non-Latin letters {letters}. "
        "Write the default in English; say \"in the language the owner speaks\" instead of naming one."
    )


@pytest.mark.parametrize("name", sorted(_defaults()))
def test_a_default_never_takes_a_delivery_turn_alone(name: str) -> None:
    budget = HOOK_DELIVERY_BUDGET_CHARS
    size = len(_defaults()[name])

    assert size <= budget // 2, (
        f"`{name}` is {size} characters against a delivery turn of {budget}: it would take a turn "
        "alone in every project. Keep the prescription; move the story to a knowledge entry."
    )
