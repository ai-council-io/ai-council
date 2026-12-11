"""Which implementation forge-service runs for each forge (ADR-213, ADR-230).

The forges themselves are one list, ``ai_council_shared.forge_providers``. This module is
forge-service's half of that list: for every forge, the code that reaches it. There are
two families and nothing in between:

* **user-scoped** — the person connects with a credential of their own: a
  :class:`~forge_service.user_scoped.UserScopedForge`. The open build carries none; a build's
  extension registers them;
* **installation** — the person installs the deployment's App (GitHub): reached through
  ``forge_installation`` rows and the App's key.

A BUILD routes the open user-scoped forges plus the ones its extension registers
(``ForgeExtension.user_scoped_forges``), joined by :func:`table_with` into one
:class:`ForgeTable`. ``main.build_deps`` builds that table once and every reader — servicer,
resolver, factory, flow provider, token connector — is handed the same one; none of them
names a forge. A forge the shared list names and the build does not carry is refused by
name (:meth:`ForgeTable.refuse_unless_carried`), never routed down another forge's road.

What an extension cannot do: replace an open forge, add an installation forge, or bring a
forge the shared list does not name — :func:`table_with` refuses each, and the service does
not start. ``tests/unit/test_shared/test_forge_providers_are_one_list.py`` holds the open
table against the list; the paid build's tests hold it to every forge the list names.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

import grpclib
import grpclib.const
from ai_council_shared.extensions import ExtensionContractError
from ai_council_shared.forge_providers import FORGE_PROVIDERS, ConnectStyle
from ai_council_shared.repo_link import GITHUB_LINKS, LinkGrammar

from forge_service.user_scoped import UserScopedForge

#: The user-scoped forges of the open build: none — every one is a build extension's.
OPEN_USER_SCOPED: Mapping[str, UserScopedForge] = MappingProxyType({})

#: The forges a person connects by installing the deployment's App — open in every build.
INSTALLATION: frozenset[str] = frozenset({"github"})

#: Why a repository that exists can still be invisible to an installation of the App.
_INSTALLATION_VISIBILITY = (
    "A private repository is visible only once it is added to your GitHub App installation."
)


@dataclass(frozen=True, slots=True)
class ForgeTable:
    """The forges one build of forge-service routes, by family."""

    user_scoped: Mapping[str, UserScopedForge]
    installation: frozenset[str]

    @property
    def provider_keys(self) -> frozenset[str]:
        """Every forge this build routes."""
        return frozenset(self.user_scoped) | self.installation

    def private_visibility(self, provider: str) -> str:
        """Why a repository that exists can be invisible to a connection to ``provider``.

        The forge's own sentence (:attr:`UserScopedForge.private_visibility`), so a forge an
        extension registers brings it along; ``""`` for a forge this build does not route.
        """
        if provider in self.installation:
            return _INSTALLATION_VISIBILITY
        forge = self.user_scoped.get(provider)
        return forge.private_visibility if forge is not None else ""

    def link_grammar(self, provider: str) -> LinkGrammar:
        """How a pasted link to ``provider`` names its repository — the forge's own grammar
        (:attr:`UserScopedForge.links`), so a forge an extension registers brings it along.
        Raises ``KeyError`` for a forge this build does not route."""
        if provider in self.installation:
            return GITHUB_LINKS
        return self.user_scoped[provider].links

    def refuse_unless_carried(self, provider: str) -> None:
        """Raise the status for a forge this build cannot route — before anything is read.

        A forge the shared list names and this build does not carry is FAILED_PRECONDITION:
        the request is sound and this installation cannot serve it. A name the list does
        not know is the caller's mistake, INVALID_ARGUMENT.
        """
        if provider in self.provider_keys:
            return
        carried = ", ".join(FORGE_PROVIDERS[key].display_name for key in sorted(self.provider_keys))
        if provider in FORGE_PROVIDERS:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"{FORGE_PROVIDERS[provider].display_name} is not part of this build of "
                f"AI Council: it connects {carried}",
            )
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unknown provider {provider!r}; expected one of {sorted(self.provider_keys)}",
        )


#: The table of the open build.
OPEN_TABLE = ForgeTable(user_scoped=OPEN_USER_SCOPED, installation=INSTALLATION)


def table_with(added: Iterable[UserScopedForge], *, base: ForgeTable | None = None) -> ForgeTable:
    """The table of a build: ``base`` (the open table) plus the user-scoped forges ``added``.

    Raises :class:`~ai_council_shared.extensions.ExtensionContractError` when an added forge
    is already routed, is not in the shared list, or is not connected with the person's own
    credential there.
    """
    table = OPEN_TABLE if base is None else base
    user_scoped = dict(table.user_scoped)
    for forge in added:
        _refuse_unfit(forge, user_scoped, table.installation)
        user_scoped[forge.provider] = forge
    return ForgeTable(user_scoped=MappingProxyType(user_scoped), installation=table.installation)


def _refuse_unfit(
    forge: UserScopedForge, routed: Mapping[str, UserScopedForge], installation: frozenset[str],
) -> None:
    key = forge.provider
    if key in routed or key in installation:
        msg = f"the extension registers a second implementation of the forge {key!r}"
        raise ExtensionContractError(msg)
    spec = FORGE_PROVIDERS.get(key)
    if spec is None:
        msg = f"the extension registers {key!r}, which ai_council_shared.forge_providers does not name"
        raise ExtensionContractError(msg)
    if spec.connect_style is not ConnectStyle.OAUTH_CODE:
        msg = (
            f"the extension registers {key!r} as a forge a person connects with their own "
            f"credential, and the shared list connects it by {spec.connect_style.value}"
        )
        raise ExtensionContractError(msg)


__all__ = [
    "INSTALLATION",
    "OPEN_TABLE",
    "OPEN_USER_SCOPED",
    "ForgeTable",
    "table_with",
]
