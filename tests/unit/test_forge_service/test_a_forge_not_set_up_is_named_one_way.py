"""A forge nobody set up is named one way, in words that hold for every way of connecting it.

Seen 2026-10-22 in Chrome on Settings → Git Forges → Bitbucket: Test connection answered "Bitbucket
is not configured for this user — set your OAuth app (client_id/secret) first." Four places in
forge-service wrote that sentence by hand, each with its own advice: two named the values in
Council's words (`client_id/secret`, where GitLab says Application ID and Secret, Bitbucket Key and
Secret or Client ID and Client secret), one sent the person to a "deployment base_url" that has been
per-user since ADR-062, and none fit a person who connects by pasting a token. The sentence now has
one source, which names the place to fix it rather than one forge's values.

The sentence the Test button answers with is pinned beside the button's other answers, in
`test_flow_provider.py::TestTestConnection`.

What it does not see: a message about a missing setup built by other words.
"""

from __future__ import annotations

import ast
from pathlib import Path

from forge_service import errors

SOURCE = Path(errors.__file__).parent
PHRASE = "is not configured for this user"


def test_the_sentence_names_the_forge_and_where_to_set_it_up_not_one_way_s_values() -> None:
    sentence = errors.not_set_up("bitbucket")

    assert sentence.startswith(f"Bitbucket {PHRASE}")
    assert "Settings → Git Forges → Bitbucket" in sentence
    for word in ("client_id", "secret", "base_url", "OAuth app"):
        assert word not in sentence


def _strings_with_the_phrase(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and PHRASE in node.value
    ]


def test_only_one_module_of_forge_service_writes_it() -> None:
    writers = {
        path.relative_to(SOURCE).as_posix(): lines
        for path in sorted(SOURCE.rglob("*.py"))
        if (lines := _strings_with_the_phrase(path))
    }

    assert writers == {"errors.py": writers.get("errors.py", [])}
    assert writers["errors.py"], "the control: the one source must be found by the same scan"
