"""grep_code's glob reaches a file at any depth under `**`, and still means what it meant.

`collect_matches` matched the glob with `Path.match`, where `**` is a single directory. A glob
written as agents write them for ripgrep — `server-spi-private/**/ModelToRepresentation.java` —
matched nothing in a tree that has the file, and the answer told the agent to change its words.
Measured 2026-09-29 on keycloak, with the bare file name as the control (3 matches). Over every
transcript on the development machine, 7 of 820 `grep_code` calls carried such a glob.

The walker now reads the glob in the project's one dialect (`glob_path_regex`) against the path
it REPORTS — relative to the project root — matched from the right as before, or from the root
when the glob starts with `/`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import regex
from parser_service import code_search as cs

_FILES = (
    "keycloak/server-spi-private/src/main/java/org/k/Model.java",
    "keycloak/services/src/main/java/org/k/Model.java",
    "dags/load.py",
    "dags/sub/extract.py",
)


def _tree(root: Path) -> Path:
    for rel in _FILES:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("toBrief\n")
    return root


def _found(root: Path, glob: str) -> set[str]:
    result = cs.collect_matches(root, regex.compile("toBrief"), glob, limit=50, context_lines=0)
    return {match.file_path for match in result.matches}


class TestADoubleStar:
    def test_in_the_middle_reaches_the_file_under_it(self, tmp_path: Path) -> None:
        found = _found(_tree(tmp_path), "server-spi-private/**/Model.java")
        assert found == {"keycloak/server-spi-private/src/main/java/org/k/Model.java"}

    def test_at_the_end_reaches_every_file_below(self, tmp_path: Path) -> None:
        assert _found(_tree(tmp_path), "dags/**") == {"dags/load.py", "dags/sub/extract.py"}

    def test_a_leading_slash_anchors_the_glob_at_the_project_root(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        assert _found(root, "/keycloak/services/**/*.java") == {
            "keycloak/services/src/main/java/org/k/Model.java",
        }
        assert _found(root, "/services/**/*.java") == set()


class TestAGlobFromTheRootKeepsTheWalkInsideIt:
    """Six projects on the stand hold more than 60 000 files and the walker stops at 20 000, so a
    zero there is a scan that gave up. A glob matched from the right can be satisfied anywhere and
    must visit everything; one anchored at the root names the only directories worth entering."""

    def test_the_rest_of_the_project_is_not_walked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        root = _tree(tmp_path)
        for index in range(20):
            (root / "noise" / f"n{index}.py").parent.mkdir(parents=True, exist_ok=True)
            (root / "noise" / f"n{index}.py").write_text("nothing\n")
        monkeypatch.setattr(cs, "_MAX_FILES_VISITED", 5)

        wide = cs.collect_matches(root, regex.compile("toBrief"), "*.py", limit=50, context_lines=0)
        anchored = cs.collect_matches(
            root, regex.compile("toBrief"), "/dags/**", limit=50, context_lines=0,
        )

        assert wide.reason == "max_files", "the control: an unanchored glob still walks everything"
        assert anchored.reason == ""
        assert {m.file_path for m in anchored.matches} == {"dags/load.py", "dags/sub/extract.py"}


class TestWhatAGlobMeantBeforeItStillMeans:
    """The controls: every shape agents wrote that `Path.match` already read right."""

    def test_a_leading_double_star(self, tmp_path: Path) -> None:
        assert len(_found(_tree(tmp_path), "**/Model.java")) == 2

    def test_a_file_name(self, tmp_path: Path) -> None:
        assert len(_found(_tree(tmp_path), "Model.java")) == 2

    def test_an_extension(self, tmp_path: Path) -> None:
        assert _found(_tree(tmp_path), "*.py") == {"dags/load.py", "dags/sub/extract.py"}

    def test_a_directory_and_a_name_is_one_level(self, tmp_path: Path) -> None:
        assert _found(_tree(tmp_path), "dags/*.py") == {"dags/load.py"}

    def test_a_name_inside_a_neighbouring_directory_is_not_claimed(self, tmp_path: Path) -> None:
        assert _found(_tree(tmp_path), "ags/*.py") == set()
