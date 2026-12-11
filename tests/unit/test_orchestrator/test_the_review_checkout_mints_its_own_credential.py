"""A private forge repository: the credential is minted where it is CONSUMED.

`resolve_review_bases` used to call `ensure_material` with no credentials, so a
sighted review of a private forge repository refused with a named reason (cause
6 of `_equip_for_sight`) instead of running. Opening that road is not wiring —
it is a decision about where a secret is allowed to exist, and about which
failures are worth asking again.

## Why the mint lives INSIDE this activity

The obvious shape — mint in the workflow, pass the credential to the activity —
is the one the analyze road uses, and it is wrong here for a reason that does
not apply there. Temporal records every activity ARGUMENT and RESULT in workflow
history as plain JSON: this deployment registers no `data_converter` and no
`payload_codec` anywhere (`temporalio.converter.default().payload_codec` is
`None` — a runtime default that appears at no call site), and the `ai-council`
namespace retains histories for 72 h. A credential passed as an argument is
therefore a credential written down. Minting inside the activity that spends it
keeps it in one process, and the token never becomes a payload.

It also costs no Temporal command, so no recorded history changes shape and no
replay fixture is needed (ADR-047 rule 5: the nondeterminism check compares
command TYPES and order, never arguments).

## The inversion this file exists to prevent

Folding the mint into an errors-as-data activity silently DELETES a retry. The
analyze road classifies a transient CREDENTIAL failure as worth repeating
(`analyze_project.py:1474` — `is_transient_remote_error(cred_error)`), because
the same forge blip that breaks the mint breaks the clone, and re-minting on the
next attempt fixes both. Temporal's retry only fires on a RAISED exception, and
errors-as-data never raises — so composing the two naively would turn "forge
hiccuped for two seconds" into a refusal, where the neighbouring road asks again
and rides on.

The split this file pins: a TRANSIENT failure raises, so `_MATERIAL_RETRY` sees
it and the activity re-mints on the next attempt; a PERMANENT one comes back as
data, because asking again cannot change it and losing the run over it costs
more than reporting it. That is the same classification analyze makes, using
Temporal's own retry instead of a hand-rolled loop — available here precisely
because mint and fetch are now one activity rather than two.

The discriminating case is `test_a_transient_forge_blip_is_raised_so_temporal_asks_again`:
against an activity that returns the transient failure as data, it fails.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.review_material import GitCredential, MaterialAccess, MaterialClone
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.review_material import resolve_review_bases

_MODULE = "orchestrator_service.activities.review_material"

_PROJECT = "p-1"
_REPO = "r-1"
_REMOTE = "https://forge.example/acme/web.git"
_WANTED = ["base-sha", "head-sha"]
_OWNER = "owner-1"

#: A fetch that reached both ends — the positive control every failure case is
#: read against. Without it, "the credential is passed" could be asserted
#: against an activity that never fetches anything.
_HEALTHY = MaterialClone(resolvable=frozenset(_WANTED))

#: git could not be asked at all. The only shape in which a missing credential
#: can surface, because a private remote refuses before any commit is looked up.
_PRIVATE = MaterialClone(
    resolvable=frozenset(),
    unreadable_reason=(
        "git fetch failed (exit=128): fatal: could not read Username for "
        "'https://forge.example': No such device or address"
    ),
)


class _Fetch:
    """`ensure_material`, recording what it was handed."""

    def __init__(self, outcome: MaterialClone) -> None:
        self._outcome = outcome
        self.creds: GitCredential | None = None
        self.calls = 0

    async def __call__(
        self,
        area: object,
        *segments: str,
        remote: str,
        wanted: object,
        access: MaterialAccess | None = None,
        **_kwargs: object,
    ) -> MaterialClone:
        self.calls += 1
        self.creds = access.creds if access else None
        return self._outcome


class _Mint:
    """`mint_forge_credential`, recording who it was asked for."""

    def __init__(self, result: ForgeCredentialResult) -> None:
        self._result = result
        self.calls: list[tuple[str, str, str, str]] = []

    async def __call__(
        self,
        user_id: str,
        provider: str,
        provider_repo_id: str,
        canonical_url: str = "",
    ) -> ForgeCredentialResult:
        self.calls.append((user_id, provider, provider_repo_id, canonical_url))
        return self._result


async def _resolve(
    fetch: _Fetch,
    mint: _Mint,
    *,
    owner_id: str = _OWNER,
    provider: str = "gitlab",
    provider_repo_id: str = "42",
) -> dict[str, Any]:
    with (
        patch(f"{_MODULE}.ensure_material", fetch),
        patch(f"{_MODULE}.mint_forge_credential", mint),
        patch(f"{_MODULE}.settings.clones_dir", Path("/clones")),
    ):
        return await resolve_review_bases(
            _PROJECT, _REPO, _REMOTE, list(_WANTED),
            owner_id, provider, provider_repo_id,
        )


@pytest.mark.asyncio
async def test_a_forge_repository_is_fetched_with_a_minted_credential() -> None:
    """The positive control, and the whole point of the change.

    Asserted on the CREDENTIAL `ensure_material` received rather than on the
    activity's return value: a version that minted a token and then dropped it
    returns exactly the same dict.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="s3cret"))

    answer = await _resolve(fetch, mint)

    assert fetch.creds is not None
    assert fetch.creds.usable
    assert fetch.creds.username == "oauth2"
    assert fetch.creds.token == "s3cret"  # noqa: S105
    assert answer["credential_reason"] == ""


@pytest.mark.asyncio
async def test_the_mint_is_asked_for_the_owner_and_the_repository_s_own_host() -> None:
    """Who the token is minted as, and which instance it is checked against.

    The owner and only the owner (ADR-024 §3 — no admin fallback, it would cross
    a company boundary), and the repository's own address as ``canonical_url``,
    because forge-service refuses to mint a token for one GitLab instance
    against a repository hosted on another (ADR-062 ``expected_host``). Passing
    an empty URL there would disable that guard silently.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="t"))

    await _resolve(fetch, mint)

    assert mint.calls == [(_OWNER, "gitlab", "42", _REMOTE)]


@pytest.mark.asyncio
async def test_the_credential_never_travels_out_of_the_activity() -> None:
    """The property that makes minting HERE worth doing.

    Everything this activity returns is written to workflow history in the
    clear. A future author who "helpfully" returns the credential for the
    workflow to reuse re-opens exactly the exposure this design avoids.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="s3cret"))

    answer = await _resolve(fetch, mint)

    printed = repr(answer)
    assert "s3cret" not in printed
    assert "oauth2" not in printed


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local", ""], ids=["local", "unset"])
async def test_a_local_repository_is_never_asked_about_at_all(
    provider: str,
) -> None:
    """A local project is the common developer install, and it has no forge.

    An unset provider means local — the reading `resolve_repos_to_sync`,
    `resolve_analyze_input` and `resolve_review_identity` already take. Minting
    for it would ask forge-service about a path on this disk.

    `credential_reason` stays EMPTY here, and that is the discriminating half:
    no credential was expected, so its absence is not a fact about the run. A
    version that reported "no credential" for every local project would put a
    forge root cause on refusals that have nothing to do with a forge.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="t"))

    answer = await _resolve(
        fetch, mint, provider=provider, provider_repo_id="",
    )

    assert mint.calls == []
    assert fetch.creds is None
    assert fetch.calls == 1
    assert answer["credential_reason"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_repo_id", "owner_id"),
    [("", _OWNER), ("42", "")],
    ids=["no-repo-id", "no-owner"],
)
async def test_a_forge_repository_with_half_an_identity_says_so(
    provider_repo_id: str, owner_id: str,
) -> None:
    """The other half: a credential WAS expected and could not be asked for.

    Completeness is judged by `mint_forge_credential` and not re-decided here —
    it short-circuits before opening a channel, so nothing is spent — because
    two answers to "is this triple complete" is exactly the drift that makes one
    of them wrong later. What comes back is a reason, and the run continues
    anonymously: a public repository still fetches.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(
        error=(
            "missing identity for credential mint: "
            f"user_id={bool(owner_id)} provider='gitlab' "
            f"provider_repo_id={bool(provider_repo_id)}"
        ),
    ))

    answer = await _resolve(
        fetch, mint,
        owner_id=owner_id, provider="gitlab", provider_repo_id=provider_repo_id,
    )

    assert fetch.creds is None
    assert fetch.calls == 1
    assert "missing identity" in answer["credential_reason"]


@pytest.mark.asyncio
async def test_a_dead_grant_still_tries_anonymously_and_carries_the_cause() -> None:
    """Public repositories must keep working, and the cause must not be erased.

    The analyze road's established behaviour, and the reason it exists: a
    permanent credential failure is not a reason to stop, because a public
    repository fetches fine without one. But when the anonymous fetch then hits
    a private remote, git says `could not read Username` — an auth-shaped
    symptom that reads as the user's own grant being dead. The remembered
    credential error is what lets the refusal name the real owner instead.
    """
    fetch = _Fetch(_PRIVATE)
    mint = _Mint(ForgeCredentialResult(
        error="forge_reauth_required:gitlab:refresh token rejected (invalid_grant)",
    ))

    answer = await _resolve(fetch, mint)

    assert fetch.calls == 1
    assert fetch.creds is None
    assert answer["unreadable_reason"] == _PRIVATE.unreadable_reason
    assert "forge_reauth_required" in answer["credential_reason"]


@pytest.mark.asyncio
async def test_a_permanent_credential_failure_is_data_not_an_exception() -> None:
    """Asking again cannot mint a grant the user never connected.

    Raising here would spend three attempts and a retry budget to arrive at the
    same sentence, and would dress a settled fact about the project as OUR
    outage.
    """
    fetch = _Fetch(_PRIVATE)
    mint = _Mint(ForgeCredentialResult(error="user not connected"))

    answer = await _resolve(fetch, mint)

    assert answer["credential_reason"] == "user not connected"


@pytest.mark.asyncio
async def test_a_transient_forge_blip_is_raised_so_temporal_asks_again() -> None:
    """The discriminating case — the inversion this file exists to prevent.

    `_MATERIAL_RETRY` allows three attempts and fires only on a RAISED
    exception. An activity that returned this as data would refuse a review over
    a two-second forge outage, while the analyze road — same failure, same
    forge — re-mints and rides on. Against such a version this test fails.

    The raised message is the finished refusal, so the sentence a person reads
    after three exhausted attempts is the same one they would have read without
    them.
    """
    fetch = _Fetch(_PRIVATE)
    mint = _Mint(ForgeCredentialResult(
        error=(
            "forge GetPushCredential unreachable at forge-service:50059: "
            "gaierror: [Errno -3] Temporary failure in name resolution"
        ),
    ))

    with pytest.raises(Exception, match="forge-service") as caught:
        await _resolve(fetch, mint)

    message = str(caught.value)
    assert "Root cause:" in message
    assert "Next step:" in message
    # The verb belongs to THIS road. "Run the analysis again" on a review page
    # sends the reader to a button that is not there.
    assert "run the review again" in message
    assert "run the analysis again" not in message


@pytest.mark.asyncio
async def test_a_transient_blip_that_did_not_break_the_fetch_is_not_raised() -> None:
    """A public repository fetched fine — there is nothing to ask again for.

    This is the half that keeps the retry from becoming a tax on every public
    project whose owner has no forge connection. It mirrors analyze, which
    retries only when the CLONE failed (`analyze_project.py:1657`), never on a
    credential error alone.
    """
    fetch = _Fetch(_HEALTHY)
    mint = _Mint(ForgeCredentialResult(
        error="forge GetPushCredential failed: UNAVAILABLE: connection refused",
    ))

    answer = await _resolve(fetch, mint)

    assert answer["resolvable"] == sorted(_WANTED)
    assert answer["unreadable_reason"] == ""
    # Carried, not raised: nothing failed, so nothing is refused. The reason is
    # available to whoever wants it and no sentence is built from it.
    assert "UNAVAILABLE" in answer["credential_reason"]


@pytest.mark.asyncio
async def test_a_transient_network_failure_of_the_fetch_itself_is_raised() -> None:
    """The same rung, one layer down, and it was missing before this change.

    A fetch killed by a TCP reset is exactly as worth repeating as a mint killed
    by one — analyze classifies both through the same `is_transient_remote_error`
    (`analyze_project.py:1474`). Leaving the fetch out would have given the
    review road a retry for the credential and none for the network, which is
    the asymmetry nobody would have chosen deliberately.
    """
    fetch = _Fetch(MaterialClone(
        resolvable=frozenset(),
        unreadable_reason=(
            "git fetch failed (exit=128): fatal: unable to access "
            "'https://forge.example': Recv failure: Connection reset by peer"
        ),
    ))
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="t"))

    with pytest.raises(Exception, match="Connection reset by peer"):
        await _resolve(fetch, mint)


@pytest.mark.asyncio
async def test_a_repository_that_is_simply_gone_is_data() -> None:
    """The control for the case above: a permanent git failure must NOT raise.

    Without it, "transient raises" could be satisfied by an activity that raises
    on every unreadable fetch — which would turn every deleted repository into
    three attempts and an outage-shaped sentence.
    """
    fetch = _Fetch(MaterialClone(
        resolvable=frozenset(),
        unreadable_reason=(
            "git fetch failed (exit=128): remote: The project you were looking "
            "for could not be found"
        ),
    ))
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="t"))

    answer = await _resolve(fetch, mint)

    assert "could not be found" in answer["unreadable_reason"]


@pytest.mark.asyncio
async def test_a_missing_end_of_the_change_is_never_a_credential_question() -> None:
    """`unresolved` means git ANSWERED — the credential worked.

    Kept apart because the two send a reader to different places: a depth that
    was too shallow is about this run, a credential is about the project's forge
    connection.
    """
    fetch = _Fetch(MaterialClone(
        resolvable=frozenset({"base-sha"}),
        unresolved_reason="head-sha is not in the clone at depth 50",
    ))
    mint = _Mint(ForgeCredentialResult(username="oauth2", token="t"))

    answer = await _resolve(fetch, mint)

    assert answer["unresolved_reason"].endswith("depth 50")
    assert answer["unreadable_reason"] == ""
