"""A calibration fixture's known answer is checked in the checkout the reviewer reads (KC-2.36).

A fixture is an entry built from the code graph; its known answer is true only while its words are in
the files of the commit the reviewer stands on. The graph can lag the line or carry a working tree's
code, so the check runs on the checkout, by one rule shared by everyone who checks.

WHAT TURNS THESE RED: the rule reading layout as words (a signature split over lines, a trailing
comma), or words as layout (names glued across a space); a fact found inside a longer name; an absent
fact read as present; a file that cannot be read taken as a fact that holds; facts that do not survive
their JSON form.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.calibration_fixture import (
    FixtureFact,
    fact_holds,
    facts_from_json,
    facts_to_json,
    normalised,
    unmet_facts,
)

pytestmark = pytest.mark.requirement("R-KR-51", "R-KR-10")

SOURCE = '''\
class UserService(Base):
    """Users."""

    def create_user(
        self,
        name: str,
        email: str,
    ) -> User:
        return User(name, email)

    def delete_user(self, user_id: int) -> None:
        pass
'''


class TestTheRuleReadsWordsNotLayout:
    def test_a_signature_split_over_lines_is_the_signature_on_one(self) -> None:
        fact = FixtureFact(path="a.py", text="def create_user(self, name: str, email: str) -> User", present=True)
        assert fact_holds(SOURCE, fact)

    def test_a_name_glued_to_another_is_not_found(self) -> None:
        assert normalised("def  f( a ,b )") == "def f(a ,b)"
        assert not fact_holds("defcreate_user(self)", FixtureFact("a.py", "def create_user(self)", present=True))

    def test_a_fact_inside_a_longer_name_is_not_found(self) -> None:
        assert not fact_holds(SOURCE, FixtureFact("a.py", "class User", present=True))
        assert fact_holds(SOURCE, FixtureFact("a.py", "class UserService", present=True))
        assert not fact_holds(SOURCE, FixtureFact("a.py", "def delete_use", present=True))
        assert not fact_holds(SOURCE, FixtureFact("a.py", "elete_user(self, user_id: int)", present=True))

    @pytest.mark.parametrize(("text", "holds"), [
        ("def create_user(self, name: str, mail: str) -> User", True),
        ("def create_user(self, name: str, email: str) -> User", False),
    ])
    def test_an_absent_fact_holds_only_where_its_words_are_not(self, text: str, holds: bool) -> None:  # noqa: FBT001
        assert fact_holds(SOURCE, FixtureFact("a.py", text, present=False)) is holds


class TestTheFactsOfACheckout:
    FACTS = (
        FixtureFact("ai-council/a.py", "def delete_user(self, user_id: int) -> None", present=True),
        FixtureFact("ai-council/a.py", "def delete_user(self, user_ident: int) -> None", present=False),
    )

    def test_facts_that_hold_leave_nothing_unmet(self) -> None:
        assert unmet_facts(self.FACTS, {"ai-council/a.py": SOURCE}.get) == []

    def test_a_changed_file_names_the_fact_it_broke(self) -> None:
        changed = SOURCE.replace("user_id", "user_ident")
        unmet = unmet_facts(self.FACTS, {"ai-council/a.py": changed}.get)
        assert len(unmet) == 2
        assert "is no longer in ai-council/a.py" in unmet[0]
        assert "is in ai-council/a.py" in unmet[1]

    def test_a_file_that_cannot_be_read_is_unmet_not_held(self) -> None:
        unmet = unmet_facts(self.FACTS, {}.get)
        assert unmet == ["ai-council/a.py could not be read in this checkout"]

    def test_no_facts_is_no_known_answer(self) -> None:
        assert unmet_facts((), {}.get) == ["the fixture names no fact to check"]

    def test_facts_survive_their_carrier(self) -> None:
        assert facts_from_json(facts_to_json(self.FACTS)) == self.FACTS
        assert facts_from_json(json.loads(facts_to_json(self.FACTS))) == self.FACTS
        assert facts_from_json("") == ()
        assert facts_from_json("not json") == ()
