"""Every write of a knowledge entry's body states beside it what is read instead of the body — its length,
`content_chars` (KR-49), and the requirement numbers it names with the rule that read them, `requirements_named` and
`requirements_named_rule` (KR-51).

The sweep raises no review for an entry longer than one review reads (`ENTRY_MAX_CHARS`), and it knows the length
only from `content_chars`: it never reads a body to measure it. A writer that changes `content` and leaves the
length behind makes the sweep judge the old text's size — a grown entry is raised and spent from the daily budget,
a shrunk one is never reviewed again. The requirement coverage report reads an item's numbers off the entry and its
body only when the rule beside them is not today's: a writer that leaves the numbers behind makes the report answer
with the old text's — a requirement the edit closed stays unnamed, one it dropped stays closed.

What it does not see: a body written through a map whose keys are not in the statement's text (`SET k += $props`)
unless the map is the one `_build_knowledge_props` builds and the call that writes it names the label; Cypher
assembled outside graph-service; a body written by a bare driver. The population is read off the source of the
whole package, every string literal and f-string, not off a list of writers.
"""

from __future__ import annotations

import ast
import pkgutil
import re
from collections.abc import Iterator
from pathlib import Path

import graph_service
import pytest
from ai_council_shared.requirements import REQUIREMENTS_NAMED_RULE
from graph_service.domain import entry_requirements
from graph_service.domain.knowledge import node_props as knowledge_node_props

#: What every write of a body states beside it, each read instead of the body by someone who never reads one.
BESIDE_THE_BODY = ("content_chars", "requirements_named", "requirements_named_rule")

#: A clause of a statement, up to the next.
_CLAUSE = (
    r"\b(?:REMOVE|RETURN|WITH|MATCH|OPTIONAL|MERGE|CREATE|UNWIND|FOREACH|CALL|DELETE|DETACH|WHERE|ON|ORDER|LIMIT"
    r"|UNION|SET)\b"
)
_SET = re.compile(rf"\bSET\b(.*?)(?={_CLAUSE}|$)", re.DOTALL)
_IS_STATEMENT = re.compile(r"\b(?:MATCH|MERGE|CREATE|SET|WHERE|RETURN)\b")
#: A write of a body: ``alias.content =`` — not ``==``, not ``content_hash``.
_BODY_WRITE = re.compile(r"\b(\w+)\.content\s*=(?!=)")
#: Reading a body's size in a statement — what the sweep must never do (it reads `content_chars`).
_BODY_SIZED = re.compile(r"size\(\s*(?:coalesce\(\s*)?\w+\.content\b(?!_)")


def _literals(tree: ast.AST) -> Iterator[str]:
    """Every string of a module: plain literals, and f-strings with each value as ``{}``."""
    parts = {id(v) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for v in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts:
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            yield "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)


def _modules() -> Iterator[tuple[str, ast.AST]]:
    for info in pkgutil.walk_packages(graph_service.__path__, prefix="graph_service."):
        spec = info.module_finder.find_spec(info.name, None)  # type: ignore[call-arg]
        if spec is None or spec.origin is None or not spec.origin.endswith(".py"):
            continue
        yield info.name, ast.parse(Path(spec.origin).read_text(encoding="utf-8"))


def body_writes_without_length(text: str, beside: str = "content_chars") -> list[str]:
    """The aliases ``text`` writes a body of and leaves without ``beside`` — its length unless named otherwise. A
    statement is judged by its SET clauses — ``WHERE k.content = $was`` reads a body — and a fragment with no clause
    in it (a part of a SET assembled in Python) whole. An alias another label binds in the same text — a label named
    through a hole (``{}``) included — is not an entry."""
    scopes = _SET.findall(text) if _IS_STATEMENT.search(text) else [text]
    missing = []
    for scope in scopes:
        for alias in dict.fromkeys(_BODY_WRITE.findall(scope)):
            bound = re.search(rf"\({alias}:(\w+|\{{\}})", text)
            if bound and bound.group(1) != "KnowledgeEntry":
                continue
            if not re.search(rf"\b{alias}\.{beside}\s*=(?!=)", scope):
                missing.append(alias)
    return missing


@pytest.mark.parametrize("beside", BESIDE_THE_BODY)
def test_every_statement_that_writes_a_body_writes_what_stands_beside_it(beside: str) -> None:
    writers = []
    wrong = []
    for name, tree in _modules():
        for text in _literals(tree):
            scopes = _SET.findall(text) if _IS_STATEMENT.search(text) else [text]
            if any(_BODY_WRITE.findall(scope) for scope in scopes):
                writers.append(name)
            if body_writes_without_length(text, beside):
                wrong.append(f"{name}: {text.strip()[:120]!r}")
    # The modules that SPELL a body write: `BODY_SET` lives in `knowledge.node_props` since RF-2.7.
    expected = ("graph_service.domain.knowledge.node_props", "graph_service.domain.call_markup_repair")
    assert all(module in writers for module in expected), (
        f"the known writers of a body are not among the strings read — the population is wrong: {sorted(set(writers))}"
    )
    assert not wrong, f"these write a knowledge entry's body and leave {beside} behind:\n" + "\n".join(wrong)


def test_the_props_an_entry_is_created_with_state_its_length() -> None:
    body = "a body with a letter beyond the basic plane: \U0001f600"
    props = knowledge_node_props._build_knowledge_props(  # noqa: SLF001
        "note", "a title", body, "markdown", [], [], "p", "2026-11-16T00:00:00+00:00",
    )
    assert props["content_chars"] == len(body) == 46


def test_the_props_an_entry_is_created_with_state_the_requirements_its_body_names() -> None:
    """From the one function every writer stores them with, so the report and the start's pass read one spelling."""
    body = "**Item.**\n\n- Требования: R-KR-02, R-KR-01…03.\n- Нужен для: R-KR-09.\n"
    props = knowledge_node_props._build_knowledge_props(  # noqa: SLF001
        "note", "a title", body, "markdown", [], [], "p", "2026-11-17T00:00:00+00:00",
    )
    assert props["requirements_named"] == '["R-KR-01", "R-KR-02", "R-KR-03"]'
    assert props["requirements_named_rule"] == REQUIREMENTS_NAMED_RULE
    assert {k: props[k] for k in BESIDE_THE_BODY[1:]} == entry_requirements.requirement_props(body)
    without = knowledge_node_props._build_knowledge_props(  # noqa: SLF001
        "note", "a title", "no line here", "markdown", [], [], "p", "2026-11-17T00:00:00+00:00",
    )
    assert without["requirements_named"] == "[]", "read and naming none is not unread"


def test_every_entry_written_through_a_map_takes_the_map_from_the_builder() -> None:
    """An entry written by `upsert_node` / `create_node_if_absent` with its label named carries the map
    `_build_knowledge_props` built in the same function — the one place a map of an entry is spelled."""
    found, wrong = 0, []
    for name, tree in _modules():
        for function in (n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)):
            built = {
                target.id
                for node in ast.walk(function) if isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call) and getattr(node.value.func, "id", "") == "_build_knowledge_props"
                for target in node.targets if isinstance(target, ast.Name)
            }
            for call in (n for n in ast.walk(function) if isinstance(n, ast.Call)):
                method = getattr(call.func, "attr", "")
                if method not in {"upsert_node", "create_node_if_absent"} or not call.args:
                    continue
                label = call.args[0]
                if not (isinstance(label, ast.Constant) and label.value == "KnowledgeEntry"):
                    continue
                found += 1
                props = call.args[2] if len(call.args) > 2 else None  # noqa: PLR2004 — (label, fqn, props)
                if not (isinstance(props, ast.Name) and props.id in built):
                    wrong.append(f"{name}.{function.name}")
    assert found, "no write of an entry through a map was read — the population is wrong"
    assert not wrong, f"these write an entry from a map not built by _build_knowledge_props: {wrong}"


def test_no_sweep_statement_measures_a_body() -> None:
    """The sweep reads the stored length: measuring the body reads every candidate's text on every pass."""
    from graph_service.domain import claim_reviews  # noqa: PLC0415

    sized = [n for n, v in vars(claim_reviews).items() if isinstance(v, str) and _BODY_SIZED.search(v)]
    assert not sized, f"these statements measure a body instead of reading content_chars: {sized}"


def test_the_judge_on_known_answers() -> None:
    assert body_writes_without_length("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content = $c, k.format = $f")
    assert body_writes_without_length("k.content = $content")
    assert not body_writes_without_length("k.content = $content, k.content_chars = $content_chars")
    assert not body_writes_without_length(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content = $c, k.content_chars = $n RETURN k",
    )
    assert not body_writes_without_length("MATCH (k) WHERE k.content = $was SET k.content_hash = $h")
    assert not body_writes_without_length("MERGE (d:KnowledgeDraft {fqn: $f}) ON CREATE SET d.content = $content")
    assert not body_writes_without_length("MATCH (k) SET k.content_hash = $h")
    assert body_writes_without_length(
        "k.content = $content, k.requirements_named_rule = $rule", "requirements_named",
    ), "the rule beside the body is not the numbers"
    assert not body_writes_without_length(
        "k.content = $c, k.requirements_named = $n, k.requirements_named_rule = $r", "requirements_named_rule",
    )
    assert _BODY_SIZED.search("RETURN size(coalesce(k.content, '')) AS chars")
    assert not _BODY_SIZED.search("WHERE coalesce(k.content_chars, 0) <= 160000")
