"""A calibration fixture states what the code graph read, and nothing else (KC-2.36, R-KR-51, R-KR-10).

The known answer of a fixture is true by construction only if its text says exactly what its facts
pin: a declaration as the graph writes it (holds), two of a class's methods while it declares more
(holds — more code than text), or the declaration with one parameter renamed (does not hold — and the
renamed text must not be in the file, or the known answer is no answer).

WHAT TURNS THESE RED: a renamed signature that renames nothing, or a type rather than a parameter; a
rename to a name the signature already holds; `self` renamed; a fixture whose text names code its facts
do not pin; a «grown» fixture of a class declaring no more than it names; an address that tells the
reviewer it is measured.
"""

from __future__ import annotations

import pytest
from ai_council_shared.calibration_fixture import fact_holds, unmet_facts
from graph_service.domain.claim_review_fixtures import (
    class_fixture,
    fixture_address,
    function_fixture,
    renamed_parameter,
)
from graph_service.domain.claim_review_queue import (
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
)

pytestmark = pytest.mark.requirement("R-KR-51", "R-KR-10")

PID = "p-1"
SOURCE = '''\
class UserService(Base):
    def create_user(self, name: str, email: str) -> User:
        return User(name, email)

    def delete_user(self, user_id: int) -> None:
        pass

    def list_users(self) -> list[User]:
        return []
'''
PATH = "repo/services/users.py"


def _function(**overrides: str) -> dict[str, str]:
    return {
        "fqn": f"{PID}::python_function/users.UserService.create_user", "name": "create_user",
        "path": PATH, "signature": "def create_user(self, name: str, email: str) -> User",
        "language": "python", "cls": "UserService", **overrides,
    }


class TestARenamedParameter:
    @pytest.mark.parametrize(("signature", "language", "renamed"), [
        ("def create_user(self, name: str, email: str) -> User", "python",
         "def create_user(self, name_value: str, email: str) -> User"),
        ("def f(*args, **kwargs) -> None", "python", "def f(*args_value, **kwargs) -> None"),
        ("function load(path: string, depth = 2): Tree", "typescript",
         "function load(path_value: string, depth = 2): Tree"),
        ("public User find(Map<String, Object> filters, int limit)", "java",
         "public User find(Map<String, Object> filters_value, int limit)"),
    ])
    def test_the_first_parameter_is_renamed_and_nothing_else(self, signature: str, language: str, renamed: str) -> None:
        assert renamed_parameter(signature, language) == renamed

    @pytest.mark.parametrize("signature", ["def ping(self) -> None", "def now() -> float", "no brackets"])
    def test_a_declaration_with_no_parameter_to_rename_has_no_untrue_twin(self, signature: str) -> None:
        assert renamed_parameter(signature, "python") is None

    def test_a_name_the_signature_already_holds_is_not_taken(self) -> None:
        assert renamed_parameter("def f(a, a_value, a_arg)", "python") == "def f(a_given, a_value, a_arg)"


class TestAFixtureSaysWhatItsFactsPin:
    def test_a_method_as_declared_holds_in_the_file_it_names(self) -> None:
        fixture = function_fixture(_function(), project_id=PID, calibration_id="c1", kind=PROBE_FIXTURE_HOLDS)
        assert fixture is not None
        assert "def create_user(self, name: str, email: str) -> User" in fixture.content
        assert "`UserService`" in fixture.content
        assert unmet_facts(fixture.facts, {PATH: SOURCE}.get) == []

    def test_a_renamed_declaration_does_not_hold_and_says_the_renamed_text(self) -> None:
        fixture = function_fixture(_function(), project_id=PID, calibration_id="c1", kind=PROBE_FIXTURE_OUTDATED)
        assert fixture is not None
        assert "name_value: str" in fixture.content
        assert "def create_user(self, name: str" not in fixture.content
        # The facts hold exactly while the stated text is untrue: the real one is there, the renamed one is not.
        assert unmet_facts(fixture.facts, {PATH: SOURCE}.get) == []
        renamed_in_file = SOURCE.replace("name: str, email", "name_value: str, email")
        assert unmet_facts(fixture.facts, {PATH: renamed_in_file}.get)

    def test_a_class_naming_two_of_more_methods_holds(self) -> None:
        row = {
            "fqn": f"{PID}::python_class/users.UserService", "name": "UserService", "path": PATH,
            "language": "python", "methods": [
                {"name": "create_user", "signature": "def create_user(self, name: str, email: str) -> User",
                 "fqn": "m1"},
                {"name": "delete_user", "signature": "def delete_user(self, user_id: int) -> None", "fqn": "m2"},
                {"name": "list_users", "signature": "def list_users(self) -> list[User]", "fqn": "m3"},
            ],
        }
        fixture = class_fixture(row, project_id=PID, calibration_id="c1")
        assert fixture is not None
        assert fixture.kind == PROBE_FIXTURE_GROWN
        assert "`create_user` and `delete_user`" in fixture.content
        assert "list_users" not in fixture.content
        assert unmet_facts(fixture.facts, {PATH: SOURCE}.get) == []

    def test_a_grown_fixture_rests_on_the_methods_it_names_not_on_their_parameters(self) -> None:
        """The text names two methods; the graph stores a signature without its defaults
        (`project_root: str | Path | None` where the file says `= None`, 13 of 45 fixtures of the first
        live set, 2026-10-16). A fact holding the whole signature would close a fixture whose statement
        is true — its facts are the declarations it names, up to their parameters."""
        source = SOURCE.replace(
            "def create_user(self, name: str, email: str)",
            'def create_user(\n        self, name: str = "x", email: str = "",\n    )',
        )
        row = {
            "fqn": f"{PID}::python_class/users.UserService", "name": "UserService", "path": PATH,
            "language": "python", "methods": [
                {"name": "create_user", "signature": "def create_user(self, name: str, email: str) -> User",
                 "fqn": "m1"},
                {"name": "delete_user", "signature": "def delete_user(self, user_id: int) -> None", "fqn": "m2"},
                {"name": "list_users", "signature": "def list_users(self) -> list[User]", "fqn": "m3"},
            ],
        }
        fixture = class_fixture(row, project_id=PID, calibration_id="c1")
        assert fixture is not None
        assert unmet_facts(fixture.facts, {PATH: source}.get) == []
        assert unmet_facts(fixture.facts, {PATH: source.replace("def delete_user(", "def remove_user(")}.get), (
            "control: a method the text names and the file no longer declares still closes it"
        )

    def test_a_class_declaring_no_more_than_two_is_no_grown_fixture(self) -> None:
        row = {"fqn": "c", "name": "UserService", "path": PATH, "methods": [
            {"name": "a", "signature": "def a(self)", "fqn": "m1"},
            {"name": "b", "signature": "def b(self)", "fqn": "m2"},
        ]}
        assert class_fixture(row, project_id=PID, calibration_id="c1") is None

    def test_a_signature_the_graph_split_over_lines_is_not_drawn(self) -> None:
        split = _function(signature="def create_user(\n    self,\n)")
        assert function_fixture(split, project_id=PID, calibration_id="c1", kind=PROBE_FIXTURE_HOLDS) is None

    def test_a_moved_declaration_no_longer_holds_at_the_checkout(self) -> None:
        fixture = function_fixture(_function(), project_id=PID, calibration_id="c1", kind=PROBE_FIXTURE_HOLDS)
        assert fixture is not None
        moved = SOURCE.replace("email: str", "email: str, admin: bool = False")
        assert not fact_holds(moved, fixture.facts[0])


def test_the_address_reads_as_any_note() -> None:
    address = fixture_address(PID, "c1", "subject", PROBE_FIXTURE_HOLDS)
    assert address.startswith(f"{PID}::knowledge/note/")
    assert len(address.rsplit("/", 1)[-1]) == 32
    assert "fixture" not in address and "probe" not in address and "calibration" not in address
    assert address != fixture_address(PID, "c1", "subject", PROBE_FIXTURE_OUTDATED)
