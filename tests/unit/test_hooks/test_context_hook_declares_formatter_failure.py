"""A render that failed must not look like "no context" (AM-1.6.b-1).

The context hook (`council-hooks context`) handles an outage well: when the transport fails or the
server answers 5xx it raises the UNAVAILABLE notice, so the agent knows the conventions did not
arrive. One path must not stay silent — the answer arrives, and is not a render — or an empty text
is indistinguishable from the legitimate "this file has no context" case: the rules were fetched and
then lost between the server and the agent, with nothing said.

mcp-server renders (`POST /hooks/file-context`), and the distinction lives in what the route
answers: a render whose text is empty is a real "nothing to say", while an answer that is
not a render means the context was thrown away. This is the same rule the read path follows in
rag-service — an empty result is a fact only when it is actually a fact.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from tests.unit.test_hooks.context_program import run_context_hook

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "an-empty-result-is-a-fact-never-fill-the-gap-from-memory",
)


def _run(tmp_path: Path, *, answer: str) -> str:
    """The context hook's output for a render route answering ``answer`` (`context_program`)."""
    run = run_context_hook(tmp_path, answer)
    shutil.rmtree(run.session_dir, ignore_errors=True)
    return run.stdout


def _render(text: str) -> str:
    return json.dumps({"text": text, "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": None})


_NOT_A_RENDER = json.dumps({"detail": "Internal Server Error"})
_SILENT_OK = _render("")
_NORMAL = _render("CONTEXT_BODY")


def test_an_answer_that_is_not_a_render_is_declared_not_silent(tmp_path: Path) -> None:
    out = _run(tmp_path, answer=_NOT_A_RENDER)

    assert out.strip(), (
        "the route answered something that is not a render and the hook said "
        "nothing — the agent proceeds believing this file has no conventions"
    )
    assert "UNAVAILABLE" in out, (
        f"no declared degradation in the hook output: {out!r}"
    )


def test_a_render_that_legitimately_has_nothing_to_say_stays_quiet(
    tmp_path: Path,
) -> None:
    """The other half, and the reason the answer's shape is the discriminator.

    Warning on every empty context would put a banner on most files and train
    the reader to skip it.
    """
    out = _run(tmp_path, answer=_SILENT_OK)

    assert "UNAVAILABLE" not in out, f"cried wolf on an honest empty context: {out!r}"


def test_a_healthy_render_is_passed_through(tmp_path: Path) -> None:
    out = _run(tmp_path, answer=_NORMAL)

    assert "CONTEXT_BODY" in out
    assert "UNAVAILABLE" not in out
