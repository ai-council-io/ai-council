"""One glob dialect reads a path the same way wherever the project reads one.

Two readers took a glob from a person or an agent, and each spoke its own dialect. `grep_code`'s
walker used `Path.match`, where `**` is ONE directory: `server-spi-private/**/X.java` matched
nothing in a tree that has the file — measured 2026-09-29 on keycloak, with the bare `X.java` as
the control (3 hits) — and the answer told the agent to change its words. Path conventions used
`glob_to_regex`, a translator written for FQN patterns: its `.` is any character, so `docs/*.md`
also claimed `docs/xymd`, and its `**/` needs at least one directory, so `**/*.md` — the
documentation rule's own glob — never reached `CLAUDE.md` at the repository root.

`glob_path_regex` is the one translation now. Each meaning below is pinned on the input where an
old dialect answered wrongly, next to the inputs every dialect has to keep agreeing on.
"""

from __future__ import annotations

import re

import pytest
from ai_council_shared.pattern_matching import (
    glob_path_regex,
    glob_reaches_directory,
    path_matches_globs,
)


def _whole(glob: str, path: str) -> bool:
    return re.fullmatch(glob_path_regex(glob), path) is not None


class TestADoubleStarIsAnyNumberOfDirectories:
    @pytest.mark.parametrize("path", ["src/a.py", "src/x/a.py", "src/x/y/z/a.py"])
    def test_in_the_middle_it_spans_none_or_many(self, path: str) -> None:
        assert _whole("src/**/*.py", path)

    @pytest.mark.parametrize("path", ["a.md", "docs/a.md", "x/y/a.md"])
    def test_at_the_start_it_spans_none_or_many(self, path: str) -> None:
        assert _whole("**/*.md", path)

    @pytest.mark.parametrize("path", ["dags/a.py", "dags/x/y/b.sql"])
    def test_at_the_end_it_takes_everything_below(self, path: str) -> None:
        assert _whole("dags/**", path)

    @pytest.mark.parametrize("path", ["dags", "dagsx/a.py", "other/dags/a.py"])
    def test_at_the_end_it_takes_neither_the_directory_nor_a_neighbour(self, path: str) -> None:
        assert not _whole("dags/**", path)

    def test_alone_it_takes_every_path(self) -> None:
        assert _whole("**", "a")
        assert _whole("**", "a/b/c.py")

    @pytest.mark.parametrize("glob", ["**/**", "a/**/**"])
    def test_repeated_it_means_what_one_means(self, glob: str) -> None:
        assert _whole(glob, "a/b")
        assert _whole(glob, "a/b/c")

    def test_a_trailing_separator_means_everything_below(self) -> None:
        assert _whole("src/", "src/a/b.py")
        assert not _whole("src/", "srcx/a.py")


class TestEveryOtherWildcardStaysInsideOneName:
    def test_a_star_does_not_cross_a_separator(self) -> None:
        assert _whole("docs/*.md", "docs/a.md")
        assert not _whole("docs/*.md", "docs/adr/a.md")

    def test_two_stars_inside_a_name_are_one_star(self) -> None:
        """As in `.gitignore`: only a WHOLE segment of `**` spans directories."""
        assert _whole("a**b.py", "axxb.py")
        assert not _whole("a**b.py", "ax/xb.py")

    def test_a_question_mark_is_one_character_but_never_a_separator(self) -> None:
        assert _whole("a?c", "abc")
        assert not _whole("a?c", "a/c")

    def test_a_class_and_a_negated_class(self) -> None:
        assert _whole("[Tt]est*.py", "Test_x.py")
        assert _whole("[Tt]est*.py", "test.py")
        assert _whole("[!a]*.py", "b.py")
        assert not _whole("[!a]*.py", "a.py")


class TestEverythingElseIsLiteral:
    def test_a_dot_is_a_dot(self) -> None:
        """The FQN translator's `.` was any character: `docs/*.md` claimed `docs/xymd`."""
        assert not _whole("docs/*.md", "docs/xymd")

    def test_regex_characters_mean_themselves(self) -> None:
        assert _whole("a+b(c)$.py", "a+b(c)$.py")
        assert not _whole("a+b(c)$.py", "aab(c)$.py")

    def test_an_unclosed_bracket_is_a_bracket(self) -> None:
        assert _whole("a[b", "a[b")


class TestADirectoryAGlobCanNeverReachIsKnownBeforeItIsOpened:
    """A walker that must not open every directory asks this before descending (`grep_code`)."""

    @pytest.mark.parametrize("directory", ["", "keycloak", "keycloak/services", "keycloak/services/src/a"])
    def test_the_fixed_prefix_and_anything_below_a_double_star(self, directory: str) -> None:
        assert glob_reaches_directory("keycloak/services/**/*.java")(directory)

    @pytest.mark.parametrize("directory", ["ui", "keycloak/model", "keycloak/model/src"])
    def test_a_directory_off_the_prefix_is_not_entered(self, directory: str) -> None:
        assert not glob_reaches_directory("keycloak/services/**/*.java")(directory)

    def test_without_a_double_star_nothing_deeper_than_the_glob_is_entered(self) -> None:
        reaches = glob_reaches_directory("dags/*.py")
        assert reaches("dags")
        assert not reaches("dags/sub")
        assert not glob_reaches_directory("*.md")("docs")

    def test_a_wildcard_segment_admits_every_name_it_matches(self) -> None:
        reaches = glob_reaches_directory("services/*/src/**")
        assert reaches("services/api-gateway/src/x")
        assert not reaches("services/api-gateway/tests")


class TestPathConventionsReadTheSameDialect:
    def test_the_documentation_rule_reaches_markdown_at_the_repository_root(self) -> None:
        """`**/*.md` is the committed-documentation rule's glob, and `CLAUDE.md` its first reader."""
        assert path_matches_globs("CLAUDE.md", ["**/*.md"])

    def test_a_path_rule_still_stops_at_its_directory(self) -> None:
        """The control: a rule's reach is unchanged where the old dialect already read it right."""
        assert path_matches_globs("services/api-gateway/src/x.py", ["services/*/src/**"])
        assert not path_matches_globs("services/api-gateway/tests/x.py", ["services/*/src/**"])
        assert not path_matches_globs("docs/adr/x.md", ["docs/*.md"])
