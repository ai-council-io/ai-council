"""A merge request names who opened it and who is asked to review it.

The review page is a queue people triage — "my merge requests", "the ones I review", "the ones
nobody reviews" — and until 2026-09-30 it could answer none of those: both forges send the
author and the reviewers in the very listing forge-service reads, and `_parse_mr` / `_parse_pr`
dropped them. The same shape as `head_sha` before it: the value arrived and was thrown away.

Measured 2026-09-30, read-only, and the payloads below are shaped from those answers:

    GitLab gitlab.example.com, 45 open merge requests in 4 repositories (40 in big-crm)
        `author`     in 45 of 45 list elements — {id, username, name, state, web_url, ...}
        `reviewers`  in 45 of 45, non-empty in 34 — the same user shape
    GitHub keycloak/keycloak, the 100 most recently updated open pull requests
        `user`                 in 100 of 100 — a `login`, NO display name
        `requested_reviewers`  in 100 of 100, non-empty in 14
        `requested_teams`      in 100 of 100, non-empty in 0

The one trap, measured on the same day: GitHub drops a reviewer from `requested_reviewers` the
moment they submit a review. In 10 of 10 sampled pull requests `GET /pulls/<n>/reviews` named
reviewers the listing did not. So on GitHub the listing answers "whose review is still
requested", not "who reviews this" — and the tests pin that it is read as exactly that.

A team shape was not measured live (keycloak requested none); `_gh_team` follows GitHub's
documented Team object, and the team is named as GitHub names it in a mention: `org/slug`.
"""
from __future__ import annotations

from typing import Any

import httpx
import pytest
from forge_service.adapter import Participant
from forge_service.github import GitHubAdapter
from forge_service.servicer import _mr_to_proto


def _gh_user(login: str, *, kind: str = "User") -> dict[str, Any]:
    """A user as GitHub's pull-request listing carries one: a login and no display name."""
    return {
        "login": login,
        "id": abs(hash(login)) % 10_000_000,
        "type": kind,
        "html_url": f"https://github.com/{login}",
        "avatar_url": f"https://avatars.githubusercontent.com/u/{login}",
        "site_admin": False,
    }


def _gh_team(slug: str, name: str) -> dict[str, Any]:
    """GitHub's documented Team object, as `requested_teams` lists it (not measured live)."""
    return {
        "id": 42,
        "slug": slug,
        "name": name,
        "html_url": f"https://github.com/orgs/keycloak/teams/{slug}",
        "privacy": "closed",
        "permission": "pull",
        "parent": None,
    }


def _gh_pr(number: int, **people: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "number": number,
        "state": "open",
        "merged": False,
        "title": f"pull request {number}",
        "body": None,
        "head": {
            "ref": f"issues/{number}",
            "sha": f"{number:040x}",
            "repo": {"full_name": "someone/keycloak"},
        },
        "base": {
            "ref": "main",
            "sha": "b" * 40,
            "repo": {"full_name": "keycloak/keycloak", "owner": {"login": "keycloak"}},
        },
        "html_url": f"https://github.com/keycloak/keycloak/pull/{number}",
        "created_at": "2026-09-01T10:00:00Z",
        "updated_at": "2026-09-01T11:00:00Z",
        "merged_at": None,
        "merge_commit_sha": None,
    }
    payload.update(people)
    return payload


def _github(payload: list[dict[str, Any]]) -> GitHubAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler),
    )
    return GitHubAdapter(client)


class TestGitHub:
    @pytest.mark.asyncio
    async def test_the_author_is_the_login_and_github_names_no_full_name(self) -> None:
        [mr] = await _github([_gh_pr(53206, user=_gh_user("shawkins"))]).list_open_mrs(
            "keycloak/keycloak",
        )

        assert mr.author == Participant(username="shawkins", name="")

    @pytest.mark.asyncio
    async def test_a_bot_author_is_named_as_github_names_it(self) -> None:
        [mr] = await _github([
            _gh_pr(53236, user=_gh_user("dependabot[bot]", kind="Bot")),
        ]).list_open_mrs("keycloak/keycloak")

        assert mr.author == Participant(username="dependabot[bot]", name="")

    @pytest.mark.asyncio
    async def test_the_reviewers_are_the_requested_people_and_teams(self) -> None:
        """A team is named as GitHub names it in a mention — `org/slug` — beside its title.

        A login cannot contain `/`, so a team can never be read as somebody's login.
        """
        [mr] = await _github([_gh_pr(
            53044,
            user=_gh_user("edewit"),
            requested_reviewers=[_gh_user("abstractj"), _gh_user("vmuzikar")],
            requested_teams=[_gh_team("core-maintainers", "Core maintainers")],
        )]).list_open_mrs("keycloak/keycloak")

        assert mr.reviewers == (
            Participant(username="abstractj", name=""),
            Participant(username="vmuzikar", name=""),
            Participant(username="keycloak/core-maintainers", name="Core maintainers"),
        )

    @pytest.mark.asyncio
    async def test_a_review_requested_only_from_a_team_is_still_a_request(self) -> None:
        """Dropping teams would read a team-only request as "no review requested" — false."""
        [mr] = await _github([_gh_pr(
            53339,
            user=_gh_user("pedroigor"),
            requested_reviewers=[],
            requested_teams=[_gh_team("sso-team", "SSO")],
        )]).list_open_mrs("keycloak/keycloak")

        assert mr.reviewers == (Participant(username="keycloak/sso-team", name="SSO"),)

    @pytest.mark.asyncio
    async def test_nothing_requested_is_an_answer(self) -> None:
        [mr] = await _github([_gh_pr(
            53360, user=_gh_user("stianst"), requested_reviewers=[], requested_teams=[],
        )]).list_open_mrs("keycloak/keycloak")

        assert mr.reviewers == ()

    @pytest.mark.asyncio
    async def test_a_listing_without_requested_reviewers_does_not_claim_there_are_none(
        self,
    ) -> None:
        [mr] = await _github([_gh_pr(47277)]).list_open_mrs("keycloak/keycloak")

        assert mr.author is None
        assert mr.reviewers is None


class TestTheWire:
    """`_mr_to_proto` carries what the parser read, absence included."""

    @pytest.mark.asyncio
    async def test_the_author_and_the_reviewers_reach_the_wire(self) -> None:
        [mr] = await _github([_gh_pr(
            53044,
            user=_gh_user("edewit"),
            requested_reviewers=[_gh_user("abstractj")],
            requested_teams=[_gh_team("core-maintainers", "Core maintainers")],
        )]).list_open_mrs("keycloak/keycloak")

        wire = _mr_to_proto(mr)

        assert (wire.author.username, wire.author.name) == ("edewit", "")
        assert [(r.username, r.name) for r in wire.reviewers] == [
            ("abstractj", ""), ("keycloak/core-maintainers", "Core maintainers"),
        ]
        assert wire.reviewers_reported is True

    @pytest.mark.asyncio
    async def test_an_empty_answer_and_no_answer_stay_apart_on_the_wire(self) -> None:
        """`repeated` has no absence of its own, so `reviewers_reported` is what carries it.

        Both pull requests put an empty list on the wire; only the flag tells "the forge said
        nobody" from "the forge said nothing". Collapse them and the page claims "no reviewer"
        on every card of an installation whose forge never answered the question.
        """
        [none_asked, not_said] = await _github([
            _gh_pr(1, user=_gh_user("a"), requested_reviewers=[], requested_teams=[]),
            _gh_pr(2, user=_gh_user("a")),
        ]).list_open_mrs("keycloak/keycloak")

        assert (list(_mr_to_proto(none_asked).reviewers), _mr_to_proto(none_asked).reviewers_reported) == (
            [], True,
        )
        assert (list(_mr_to_proto(not_said).reviewers), _mr_to_proto(not_said).reviewers_reported) == (
            [], False,
        )

    @pytest.mark.asyncio
    async def test_no_author_travels_as_an_empty_username(self) -> None:
        """Every pull request has an author, so an empty username can only mean the producer
        did not name one — the reader takes it as "not known"."""
        [mr] = await _github([_gh_pr(8)]).list_open_mrs("keycloak/keycloak")

        assert _mr_to_proto(mr).author.username == ""
