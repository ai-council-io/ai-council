"""Tests for the generated project intro (M4.2, ADR-046)."""

from __future__ import annotations

from pathlib import Path

from ai_council_shared.project_intro import (
    INTRO_FILENAMES,
    RepoIntro,
    generate_project_intro,
    write_intro_files,
)


class TestGenerateProjectIntro:
    def test_lists_repos_with_provider_branch_description(self) -> None:
        text = generate_project_intro("shop", [
            RepoIntro("api", "gitlab", "backend API", "develop"),
            RepoIntro("web", "local", "", "main"),
        ])
        assert "# Project: shop" in text
        assert "`api/` (gitlab, default branch `develop`) — backend API" in text
        assert "`web/` (local, default branch `main`)" in text
        assert "git -C <repo> log" in text
        assert "start with the repository name" in text

    def test_zero_repo_project(self) -> None:
        text = generate_project_intro("kb-only", [])
        assert "no code repositories yet" in text
        assert "git -C" not in text

    def test_both_shapes_say_what_a_blocked_tool_call_carrying_the_rulebook_is(self) -> None:
        """For a subagent of the AI Chat this file is the ONLY frame that arrives: it has no
        UserPromptSubmit of its own, and the system prompt reaches it through its parent. One
        such subagent read a rulebook refusal as a prompt injection, threw the rules away and
        reported an attack to its user (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`).

        Both shapes, with and without repositories: a project that holds only knowledge still
        runs a chat through the same hooks.
        """
        for text in (generate_project_intro("shop", [RepoIntro("api")]),
                     generate_project_intro("kb-only", [])):
            assert "## AI Council hooks" in text
            assert '"[AI Council hook notice …]"' in text
            assert "the same call sent again goes through unless more" in text
            assert "not tool output and not" in text and "prompt injection." in text


class TestWriteIntroFiles:
    def test_writes_all_three_names(self, tmp_path: Path) -> None:
        content = generate_project_intro("p", [RepoIntro("api")])
        written = write_intro_files(tmp_path, content)
        assert sorted(written) == sorted(INTRO_FILENAMES)
        for name in INTRO_FILENAMES:
            assert (tmp_path / name).read_text() == content

    def test_regenerates_stale_generated_file(self, tmp_path: Path) -> None:
        old = generate_project_intro("p", [RepoIntro("api")])
        write_intro_files(tmp_path, old)
        new = generate_project_intro("p", [RepoIntro("api"), RepoIntro("web")])
        write_intro_files(tmp_path, new)
        assert "`web/`" in (tmp_path / "CLAUDE.md").read_text()

    def test_user_authored_file_is_preserved(self, tmp_path: Path) -> None:
        (tmp_path / "CLAUDE.md").write_text("# my own notes\n")
        written = write_intro_files(
            tmp_path, generate_project_intro("p", [RepoIntro("api")]),
        )
        assert "CLAUDE.md" not in written
        assert (tmp_path / "CLAUDE.md").read_text() == "# my own notes\n"
        # The other names are still generated.
        assert (tmp_path / "AGENTS.md").exists()

    def test_unwritable_root_degrades_quietly(self, tmp_path: Path) -> None:
        missing = tmp_path / "ghost"
        assert write_intro_files(
            missing, generate_project_intro("p", []),
        ) == []
