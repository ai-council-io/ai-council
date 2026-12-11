"""ticketing-service drives the trackers its build carries, and names one it does not carry.

The shared list (`ai_council_shared.ticket_providers`) names every tracker Council knows — it is
open vocabulary, and the database CHECK constraints are written from it (ADR-230 rule 5). Which of
them a build can READ is the adapter registry: the open adapters plus what the build's extension
registers (`TicketingExtension.adapters`, ADR-230 §3). So a credential or a binding for Jira can
exist on an installation whose build has no Jira adapter, and the servicer must say exactly that —
not "no credentials are saved", which sends the person to re-enter a key they already saved.

Mutations that turn these red: drop the build check from `_adapter_for` (the refusal becomes
"no credentials"); let `adapters_with` accept a second adapter for an open provider, or one the
shared list does not name; have `main.build_servicer` ignore the extension.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import grpclib
import pytest
from ai_council_proto.ai_council.ticketing.v1 import (
    GetTicketAttachmentRequest,
    GetTicketRequest,
    ListChangedTicketsRequest,
    ResolveProjectRequest,
)
from ai_council_proto.ai_council.ticketing.v1 import (
    TestConnectionRequest as ConnectionRequest,  # avoid pytest Test* collection
)
from ai_council_shared.extensions import ExtensionContractError
from ticketing_service import factory, main
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.extension import TicketingExtension
from ticketing_service.factory import OPEN_ADAPTERS, adapters_with
from ticketing_service.servicer import TicketingServicer

_WITHOUT_JIRA = {key: adapter for key, adapter in OPEN_ADAPTERS.items() if key != "jira"}


class _Resolver:
    """Records who asked for a credential, and answers with one (or with none)."""

    def __init__(self, credential: TicketCredential | None) -> None:
        self.credential = credential
        self.asked: list[str] = []

    async def resolve(self, _user_id: str, provider: str) -> TicketCredential | None:
        self.asked.append(provider)
        return self.credential


# A public address literal: the outbound guard judges it without a DNS lookup, and the stand-in
# adapter below never sends anything to it.
_CREDENTIAL = TicketCredential(base_url="https://8.8.8.8", api_key="k")


class _StandInJira:
    """An adapter class as an extension would register it; it reads nothing."""

    provider: ClassVar[str] = "jira"
    reading_version: ClassVar[int] = 1

    def __init__(self, **_kwargs: Any) -> None:  # noqa: ANN401 — the registry's keyword call
        pass

    async def get_ticket(self, _external_id: str, _project: str) -> None:
        return None


class _StandInGitHub(_StandInJira):
    provider: ClassVar[str] = "github"


class _StandInYouTrack(_StandInJira):
    provider: ClassVar[str] = "youtrack"


class _Adds(TicketingExtension):
    def __init__(self, *added: type) -> None:
        self._added = added

    def adapters(self) -> tuple[Any, ...]:
        return self._added


def _servicer(resolver: _Resolver, adapters: Any = None) -> TicketingServicer:  # noqa: ANN401
    kwargs: dict[str, Any] = {} if adapters is None else {"adapters": adapters}
    return TicketingServicer(
        settings=object(),  # type: ignore[arg-type]
        state_client=object(),  # type: ignore[arg-type]
        resolver=resolver,  # type: ignore[arg-type]
        http=object(),  # type: ignore[arg-type]
        **kwargs,
    )


_CALLS: list[tuple[str, Callable[[str], Any]]] = [
    ("test_connection", lambda p: ConnectionRequest(user_id="u", provider=p, project_identifier="KC")),
    ("list_changed_tickets", lambda p: ListChangedTicketsRequest(user_id="u", provider=p, project_identifier="KC")),
    ("get_ticket", lambda p: GetTicketRequest(user_id="u", provider=p, external_id="KC-1")),
    ("get_ticket_attachment", lambda p: GetTicketAttachmentRequest(user_id="u", provider=p, content_url="https://8.8.8.8/a")),
    ("resolve_project", lambda p: ResolveProjectRequest(user_id="u", provider=p, project_url="https://8.8.8.8/browse/KC")),
]


@pytest.mark.parametrize(("method", "make_request"), _CALLS)
async def test_a_listed_tracker_this_build_does_not_carry_is_named_as_missing_from_the_build(
    method: str, make_request: Callable[[str], Any],
) -> None:
    resolver = _Resolver(_CREDENTIAL)

    with pytest.raises(grpclib.GRPCError) as refused:
        await getattr(_servicer(resolver, _WITHOUT_JIRA), method)(make_request("jira"))

    assert refused.value.status is grpclib.Status.FAILED_PRECONDITION, refused.value
    message = str(refused.value.message)
    assert "Jira" in message and "not part of this build" in message, message
    assert "credentials" not in message.lower(), f"a saved key was called missing: {message}"
    assert resolver.asked == [], "the credential was looked up for a tracker this build cannot read"


@pytest.mark.parametrize(("method", "make_request"), _CALLS)
async def test_a_provider_nobody_lists_is_the_callers_mistake(
    method: str, make_request: Callable[[str], Any],
) -> None:
    with pytest.raises(grpclib.GRPCError) as refused:
        await getattr(_servicer(_Resolver(_CREDENTIAL)), method)(make_request("youtrack"))

    assert refused.value.status is grpclib.Status.INVALID_ARGUMENT, refused.value
    assert "'youtrack'" in str(refused.value.message)


async def test_control_a_carried_tracker_without_a_saved_key_still_says_no_credentials() -> None:
    """The refusal above is the build's, not a new answer for every missing adapter-or-key."""
    resolver = _Resolver(None)

    answer = await _servicer(resolver, _WITHOUT_JIRA).test_connection(
        ConnectionRequest(user_id="u", provider="github", project_identifier="o/r"),
    )

    assert resolver.asked == ["github"]
    assert answer.status.operational is False
    assert "No GitHub credentials are saved" in answer.status.message


class TestTheBuildsRegistry:
    def test_with_nothing_added_it_is_the_open_adapters(self) -> None:
        assert dict(adapters_with(())) == dict(OPEN_ADAPTERS)

    def test_an_extension_adds_a_listed_tracker(self) -> None:
        registry = adapters_with((_StandInJira,), open_adapters=_WITHOUT_JIRA)

        assert registry["jira"] is _StandInJira
        assert set(registry) == set(_WITHOUT_JIRA) | {"jira"}

    def test_an_extension_may_not_replace_an_open_adapter(self) -> None:
        with pytest.raises(ExtensionContractError, match="'github'"):
            adapters_with((_StandInGitHub,))

    def test_an_extension_may_not_bring_a_tracker_the_shared_list_does_not_name(self) -> None:
        with pytest.raises(ExtensionContractError, match="'youtrack'"):
            adapters_with((_StandInYouTrack,), open_adapters=_WITHOUT_JIRA)


class TestTheServiceTakesItsBuildsExtension:
    @staticmethod
    def _build(
        monkeypatch: pytest.MonkeyPatch, extension: TicketingExtension, resolver: _Resolver,
    ) -> TicketingServicer:
        monkeypatch.setattr(factory, "OPEN_ADAPTERS", _WITHOUT_JIRA)
        monkeypatch.setattr(main, "load_extension", lambda _package, _contract: extension)
        return main.build_servicer(
            settings=object(), state_client=object(), resolver=resolver, http=object(),  # type: ignore[arg-type]
        )

    async def test_what_the_extension_registers_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        servicer = self._build(monkeypatch, _Adds(_StandInJira), _Resolver(_CREDENTIAL))

        answer = await servicer.get_ticket(GetTicketRequest(user_id="u", provider="jira", external_id="KC-1"))

        assert answer.found is False, "the extension's adapter answered: this ticket is not there"

    async def test_control_without_the_extension_the_same_call_is_refused(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer = self._build(monkeypatch, TicketingExtension(), _Resolver(_CREDENTIAL))

        with pytest.raises(grpclib.GRPCError) as refused:
            await servicer.get_ticket(GetTicketRequest(user_id="u", provider="jira", external_id="KC-1"))

        assert refused.value.status is grpclib.Status.FAILED_PRECONDITION

    def test_an_extension_that_breaks_the_contract_stops_the_start(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(ExtensionContractError):
            self._build(monkeypatch, _Adds(_StandInGitHub), _Resolver(_CREDENTIAL))
