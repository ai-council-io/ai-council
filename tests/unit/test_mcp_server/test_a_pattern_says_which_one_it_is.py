"""A rendered pattern says WHICH pattern and what the entity does in it (AF-199).

`<pattern type="repository" confidence="0.9" />` answers neither question, and
both answers were already in the payload: the Cypher selected `r.role`, the
gateway schema declared it, the TS type declared it — and this renderer, the last
reader in the chain, printed neither it nor the pattern's identity.

The subject comes from the FQN, not from a `name` property, and that is a
decision recorded in `knowledge/note/1149a495468347efa78da9a106d06e8a`: the IMPLEMENTS_PATTERN edges are the
authority, the FQN is derived from them at write time, and a third copy on the
node is the one that would drift.
"""

from __future__ import annotations

import pytest
from mcp_server.tools.formatters import _pattern_subject, format_entity

_ENTITY = {"fqn": "p::c.UserRepository", "name": "UserRepository", "node_type": "Class"}


def _rendered(**pattern: object) -> str:
    return format_entity({"entity": _ENTITY, "patterns": [pattern]})


class TestThePatternIsIdentified:
    def test_the_subject_and_the_role_both_reach_the_page(self) -> None:
        out = _rendered(
            fqn="p::pattern/repository:UserRepository-UserRepositoryImpl",
            pattern_type="repository", confidence=0.9, role="implementation",
        )
        assert 'subject="UserRepository-UserRepositoryImpl"' in out
        assert 'role="implementation"' in out
        assert 'type="repository"' in out

    def test_a_missing_role_is_simply_absent_rather_than_invented(self) -> None:
        out = _rendered(
            fqn="p::pattern/factory:WidgetFactory", pattern_type="factory",
            confidence=0.5, role=None,
        )
        assert "role=" not in out
        assert 'subject="WidgetFactory"' in out


class TestTheSubjectIsReadWholeRatherThanParsed:
    @pytest.mark.parametrize(
        ("fqn", "subject"),
        [
            ("p::pattern/repository:UserRepository-UserRepositoryImpl",
             "UserRepository-UserRepositoryImpl"),
            # A participant whose own name carries a dash. Splitting on `-` would
            # report "Order" and "Service-OrderRepo" as separate participants, which
            # is a wrong answer where "shown whole" is merely a long one.
            ("p::pattern/repository:Order-Service-OrderRepo", "Order-Service-OrderRepo"),
            ("p::pattern/singleton:Config", "Config"),
            # The hash of the participants tells two `Builder` factories apart (node identity,
            # 2026-10-06); a person reads which classes, and the hash names none of them.
            ("p::pattern/factory:Builder@1a2b3c4d", "Builder"),
            # No participants at all — the detector writes `unknown`, and passing
            # that through is more honest than blanking it.
            ("p::pattern/observer:unknown", "unknown"),
            # No FQN in the payload: a fact about the payload, not the pattern.
            ("", ""),
        ],
    )
    def test_the_tail_after_the_type_is_the_subject(self, fqn: str, subject: str) -> None:
        assert _pattern_subject(fqn) == subject

    def test_the_project_id_never_leaks_into_the_subject(self) -> None:
        """The FQN starts with a UUID; a reader does not need it twice on the page."""
        subject = _pattern_subject(
            "a1000000-0000-4000-8000-000000000001::pattern/repository:UserRepo",
        )
        assert subject == "UserRepo"
