"""The AI chat's model: what this installation offers, and what a project chose.

Same shape as the reviewer's setting (ADR-165/166, ``review_service.domain.
review_settings``), with one difference that follows from where the chat runs: the
bridge is a HOST process, so it reads the CLI's own configuration directly instead of
asking a worker over Temporal.

**What this does not do — read before relying on it.**

* The offer is what the operator NAMED in the ``env`` block of the CLI's settings
  file (``ai_council_shared.host_claude``). It is not the gateway's catalogue: an id
  the gateway serves but the settings never mention cannot be discovered here.
* A missing or unreadable settings file is not an error (the CLI itself ignores it):
  the offer falls back to the built-in Claude list and ``source`` names the problem.
* It does not watch the file. Each call re-reads it, so a change is seen on the next
  request or turn, never sooner.
* It does not validate an id against the endpoint. A typo reaches the gateway and
  fails there, with the gateway's own words.

**Stored value vs offered value.** A project that chose nothing gets the offer's
default. A project that chose something the installation no longer offers is REFUSED
(``UnusableChatModelError``), never silently replaced — the same rule the reviewer
setting follows. Because the bridge's HTTP door is GET-only (``websockets``' request
parser accepts no other method and no body), the choice is written through the
gateway's generic ``PATCH /projects/{id}/settings``; the refusal therefore happens
when the chat opens and before every turn, not at save time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ai_council_shared.host_claude import BUILT_IN_CLAUDE_MODELS, HostClaudeSettings

#: The key of the project settings blob this module reads. The blob is shared by
#: every feature (ADR-035); nothing outside this section is ours.
SETTINGS_SECTION = "chat"


@dataclass(frozen=True)
class ChatModel:
    """One model a project may choose: the id the CLI runs, and the name a person sees."""

    id: str
    label: str


class ChatModelsSettingError(ValueError):
    """The host's settings name a model list that cannot be used as an offer."""


@dataclass(frozen=True)
class ChatModelOffer:
    """The models this installation offers a project, in the order a person sees them.

    The FIRST is the default — the model of a project that chose none. One list, not a
    list and a separately configured default, so the two cannot disagree.
    """

    models: tuple[ChatModel, ...]
    #: Where the list came from, for the settings page: the CLI's settings file, or
    #: the built-in list with the reason it was used.
    source: str

    def __post_init__(self) -> None:
        if not self.models:
            msg = "an installation must offer at least one chat model"
            raise ValueError(msg)

    @property
    def default(self) -> str:
        """The model a project that chose none runs."""
        return self.models[0].id

    @property
    def ids(self) -> tuple[str, ...]:
        """Every offered id, in the order offered."""
        return tuple(model.id for model in self.models)

    @classmethod
    def built_in(cls, *, source: str = "the built-in list") -> ChatModelOffer:
        """What an installation that names no models offers."""
        return cls(
            models=tuple(
                ChatModel(id=model_id, label=label)
                for model_id, label in BUILT_IN_CLAUDE_MODELS
            ),
            source=source,
        )

    @classmethod
    def from_host(cls, settings: HostClaudeSettings) -> ChatModelOffer:
        """The offer the host CLI's settings name, or the built-in list when they name none.

        Refused, never repaired: an id with whitespace cannot be a full id, and two
        spellings of one model would make the page show the same choice twice. Every
        refusal names the file it came from. An unreadable file is NOT a refusal — the
        CLI would run without it too — but the reason travels in ``source`` so the
        page can say why the built-in list is on screen.
        """
        if not settings.models:
            if settings.problem:
                return cls.built_in(
                    source=f"the built-in list — {settings.path} could not be read "
                    f"({settings.problem})",
                )
            return cls.built_in(
                source=f"the built-in list — {settings.path} names no model",
            )
        return cls.from_ids(settings.models, source=str(settings.path))

    @classmethod
    def from_ids(
        cls, ids: Iterable[str], *, source: str,
    ) -> ChatModelOffer:
        """The offer a list of ids names; ``label`` is the id itself.

        The CLI's ``env`` carries ids, not display names, so the id is the honest
        label. Refused (naming ``source``) for an empty id, whitespace in it, or the
        same id twice.
        """
        models: list[ChatModel] = []
        for raw_id in ids:
            model_id = str(raw_id).strip()
            if not model_id:
                msg = f"{source} names no model id"
                raise ChatModelsSettingError(msg)
            if any(char.isspace() for char in model_id):
                msg = (
                    f"{source}: the model id {model_id!r} contains whitespace — write it "
                    "exactly as the model gateway names it"
                )
                raise ChatModelsSettingError(msg)
            if any(model.id == model_id for model in models):
                msg = f"{source} lists the model {model_id!r} twice"
                raise ChatModelsSettingError(msg)
            models.append(ChatModel(id=model_id, label=model_id))
        if not models:
            msg = f"{source} offers no model"
            raise ChatModelsSettingError(msg)
        return cls(models=tuple(models), source=source)


@dataclass(frozen=True)
class ChatSettings:
    """The model a project chose. Which one a project that chose none gets is the
    installation's (``ChatModelOffer.default``), not this class's."""

    model: str


class UnusableChatModelError(ValueError):
    """A project's chat setting names a model this installation does not offer."""


def checked(*, model: object, offer: ChatModelOffer) -> ChatSettings:
    """``model`` as a setting, or a refusal naming what is not offered.

    The ONE rule for what may be read and what may be run: a value that would be
    refused here can never start a turn.
    """
    if not isinstance(model, str) or model not in offer.ids:
        msg = (
            f"the chat model {model!r} is not offered on this installation; choose one "
            f"of {', '.join(offer.ids)} in Settings > AI chat"
        )
        raise UnusableChatModelError(msg)
    return ChatSettings(model=model)


def read_chat_settings(
    project_settings: Mapping[str, object], offer: ChatModelOffer,
) -> ChatSettings:
    """The project's chat model, from its settings blob and the installation's offer.

    No section, or a section that leaves the key out, means the default — the project
    has not chosen. A value that IS there and is not offered is refused
    (``UnusableChatModelError``), never replaced.
    """
    section = project_settings.get(SETTINGS_SECTION)
    if section is None:
        return ChatSettings(model=offer.default)
    if not isinstance(section, Mapping):
        msg = f"the project's chat settings are not an object: {section!r}"
        raise UnusableChatModelError(msg)
    return checked(model=section.get("model", offer.default), offer=offer)


def as_section(settings: ChatSettings) -> dict[str, str]:
    """The section a project's settings store for ``settings``."""
    return {"model": settings.model}


__all__ = [
    "SETTINGS_SECTION",
    "ChatModel",
    "ChatModelOffer",
    "ChatModelsSettingError",
    "ChatSettings",
    "UnusableChatModelError",
    "as_section",
    "checked",
    "read_chat_settings",
]
