"""Tests for repository name slugification (ADR-046, M1.1).

``repositories.name`` becomes an on-disk directory name under the project
root (``/clones/<project_id>/<name>``), so the slug must be filesystem-safe:
no path separators, no leading dots (hidden dirs / traversal), never empty.
"""

from __future__ import annotations

import pytest
from state_service.repo_slug import dedupe_repo_name, slugify_repo_name


class TestSlugifyRepoName:
    def test_forge_url_last_segment(self) -> None:
        assert (
            slugify_repo_name("https://gitlab.example.com/dwh/northwind/airflow.git")
            == "airflow"
        )

    def test_git_suffix_stripped_once(self) -> None:
        assert slugify_repo_name("https://github.com/org/repo.git") == "repo"
        assert slugify_repo_name("https://github.com/org/repo") == "repo"

    def test_trailing_slash_ignored(self) -> None:
        assert slugify_repo_name("https://github.com/org/repo/") == "repo"

    def test_local_path_basename(self) -> None:
        assert slugify_repo_name("/projects/my_app") == "my_app"

    def test_local_scheme_falls_back(self) -> None:
        # ``local://<uuid>`` canonical URLs carry no meaningful name.
        assert (
            slugify_repo_name("local://8b9c0d", fallback="My Project")
            == "My-Project"
        )

    def test_unsafe_chars_collapsed(self) -> None:
        assert slugify_repo_name("we ird/na?me*") == "na-me"

    def test_leading_dots_stripped(self) -> None:
        # ".." or ".hidden" must never become a directory name as-is.
        assert slugify_repo_name("https://host/org/..") == "repo"
        assert slugify_repo_name("https://host/org/.hidden") == "hidden"

    def test_empty_becomes_fallback_then_repo(self) -> None:
        assert slugify_repo_name("", fallback="") == "repo"
        assert slugify_repo_name("///", fallback="") == "repo"

    @pytest.mark.parametrize(
        "raw", ["repo", "my-repo", "My.Repo_2", "r" * 255],
    )
    def test_safe_names_pass_through(self, raw: str) -> None:
        assert slugify_repo_name(raw) == raw[:255]


class TestDedupeRepoName:
    def test_no_collision_returns_name(self) -> None:
        assert dedupe_repo_name("repo", set()) == "repo"

    def test_collision_appends_suffix(self) -> None:
        assert dedupe_repo_name("repo", {"repo"}) == "repo-2"

    def test_suffix_increments_until_free(self) -> None:
        assert dedupe_repo_name("repo", {"repo", "repo-2", "repo-3"}) == "repo-4"

    def test_suffix_respects_length_cap(self) -> None:
        name = "r" * 255
        deduped = dedupe_repo_name(name, {name})
        assert len(deduped) <= 255
        assert deduped.endswith("-2")
