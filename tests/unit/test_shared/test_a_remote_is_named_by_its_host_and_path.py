"""Two spellings of one repository are one repository — and two repositories are two.

`ai_council_shared.git_remote` answers one question for every caller that holds a git
remote and must find the repository it names: which ``(host, path)`` is this? Git emits a
repository's address in several shapes (``https://``, ``ssh://``, the scp-like
``git@host:path``, with or without ``.git``, with credentials in the URL), and a developer's
checkout routinely carries a different one from the one Council recorded. Comparing the
strings sends the review to "no such repository" on the most ordinary input there is.

The negative half is load-bearing too: a remote that cannot be read must not "match" another
unreadable one. Two empties are not the same repository, and a local path is not a forge
address.
"""
from __future__ import annotations

import pytest
from ai_council_shared.git_remote import remote_identity, same_remote

_ONE_REPOSITORY = ("gl.example.test", "team/repo")


@pytest.mark.parametrize(
    "url",
    [
        "git@gl.example.test:team/repo.git",                # scp-like SSH, git's default
        "git@gl.example.test:team/repo",                    # scp, no .git
        "https://gl.example.test/team/repo.git",            # HTTPS
        "https://gl.example.test/team/repo/",               # trailing slash
        "ssh://git@gl.example.test/team/repo.git",          # ssh:// scheme
        "ssh://git@gl.example.test:2222/team/repo.git",     # ssh:// with a port
        "https://GL.EXAMPLE.TEST/team/repo.git",            # host case
        "https://oauth2:secret@gl.example.test/team/repo",  # credentials in the URL
        "  https://gl.example.test/team/repo.git\n",        # what `git remote get-url` prints
    ],
)
def test_every_spelling_git_emits_reduces_to_one_identity(url: str) -> None:
    assert remote_identity(url) == _ONE_REPOSITORY


def test_the_path_is_compared_the_way_a_forge_routes_it() -> None:
    """GitLab and GitHub route a project path case-insensitively, so a checkout cloned as
    `Team/Repo` addresses the repository Council recorded as `team/repo`."""
    assert same_remote(
        "https://gl.example.test/Team/Repo.git", "git@gl.example.test:team/repo.git",
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("https://gl.example.test/team/repo", "https://gl.example.test/team/repo-2"),
        ("https://gl.example.test/team/repo", "https://other.example.test/team/repo"),
        ("https://gl.example.test/team/sub/repo", "https://gl.example.test/team/repo"),
    ],
)
def test_two_repositories_stay_two(left: str, right: str) -> None:
    assert not same_remote(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("", ""),
        ("/projects/northwind-dwh", "/projects/northwind-dwh"),
        ("not a url", "not a url"),
    ],
)
def test_what_cannot_be_read_matches_nothing(left: str, right: str) -> None:
    """The control: a comparison that reduced both sides to ("", "") and called them equal
    would pick the first repository of any project for any caller whose remote is odd."""
    assert remote_identity(left) == ("", "")
    assert not same_remote(left, right)
