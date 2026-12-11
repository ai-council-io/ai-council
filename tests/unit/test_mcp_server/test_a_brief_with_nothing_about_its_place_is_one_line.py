"""CD-5: `brief_me_on` about a place the base holds nothing about answers in one line.

On keycloak-bench 54 of 117 briefs returned no entry at all (`knowledge/note/572982348c904182ac21d13f6d6f807c`)
and still came back as a multi-line document — an architecture group, then whatever the scope added.
The answer the agent acts on is the one sentence that nothing is recorded; it keeps the `file=`
attribute, because the KB-first gate's marker (`council-hooks kb-marker`) opens the gate for that place by
reading it (`tool_answer.rs`).

The brief is built by the formatter the tool answers through, from the shape rag-service returns.

WHAT TURNS THESE RED: an empty brief printed as a document; a one-line brief that drops the file,
the summary, or a failure marker; a brief with an entry or a rule cut to one line.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.enforcement import _brief_reply

SUMMARY = "No saved knowledge for this entity. After your work, consider calling store_knowledge."


def _brief(**over: Any) -> dict[str, Any]:  # noqa: ANN401
    return {
        "target_fqn": "proj::java_class/org.keycloak.Foo", "target_type": "JavaClass",
        "target_file": "services/src/main/java/org/keycloak/Foo.java",
        "arch_context": {"arch_group": "core", "layer": "", "bounded_context": "auth"},
        "knowledge": [], "replaced_approach": [], "conventions": [], "dependencies": [],
        "smells": [], "findings": [], "similar": [], "summary": SUMMARY, "degraded": [],
        **over,
    }


def test_a_place_with_nothing_recorded_is_one_line_naming_its_file() -> None:
    out = _brief_reply(_brief())

    assert len(out.splitlines()) == 1, f"a brief with nothing in it is a document:\n{out}"
    assert 'file="services/src/main/java/org/keycloak/Foo.java"' in out, out
    assert SUMMARY in out and out.endswith("</brief>"), out


def test_a_brief_carrying_an_entry_or_a_rule_is_whole() -> None:
    entry = {"type": "note", "title": "How Foo signs", "content": "FOO-BODY", "fqn": "proj::knowledge/note/a"}
    rule = {"severity": "must", "name": "rule", "description": "RULE-BODY"}

    with_entry = _brief_reply(_brief(knowledge=[entry], summary=""))
    with_rule = _brief_reply(_brief(conventions=[rule]))

    assert "FOO-BODY" in with_entry and len(with_entry.splitlines()) > 1, with_entry
    assert "RULE-BODY" in with_rule and len(with_rule.splitlines()) > 1, with_rule


def test_a_failed_read_is_never_folded_into_the_line() -> None:
    out = _brief_reply(_brief(summary="", degraded=[{"kind": "knowledge", "target": "x", "detail": "deadline"}]))

    assert "deadline" in out, f"the failure marker was dropped: {out}"
