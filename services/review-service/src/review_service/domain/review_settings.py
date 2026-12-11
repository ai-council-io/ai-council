"""Which model reviews a project's changes, and in which language (ADR-165), chosen from
the models the INSTALLATION offers (ADR-166).

A project setting — section ``review`` of the project's settings (ADR-035) — and this
module is the one reader of it. Until ADR-165 four callers named the reviewer, each
sending one constant: the review screen, the MR sweep and two MCP tools. "Who reviewed
this" had four places to drift from, and the owner had none to change it. Now no
request names a reviewer; review-service reads the project's choice at the start of
every run and signs the verdicts with it.

**What is on offer belongs to the installation, not to this module** (ADR-166). The
host worker's ``claude`` CLI may talk to the operator's own model gateway
(``ANTHROPIC_BASE_URL`` → LiteLLM, vLLM, …), and then the models it can run are the
gateway's — Qwen, say. The CLI sends a FULL id verbatim: measured on 2.1.281 against a
recording gateway, ``--model claude-sonnet-5`` arrived as ``claude-sonnet-5`` even with
``ANTHROPIC_DEFAULT_SONNET_MODEL`` and ``ANTHROPIC_MODEL`` set (those remap only the
aliases; the control ``--model sonnet`` arrived remapped). So a Claude list on such an
installation offers only ids the gateway either refuses — every review fails — or
quietly maps to another model, which then signs as Claude.

The list has two sources. ``AI_COUNCIL_REVIEW_MODELS`` names it explicitly, and that
value always wins. When the variable is empty, review-service asks the host worker —
the only process that can read the service user's ``~/.claude/settings.json`` — for
the models named there and adopts the answer at runtime (``review_service.host_models``).
An installation that names none in either place keeps `BUILT_IN_REVIEW_MODELS`.

**What this does NOT do.**

* It does not prove the host worker ACCEPTS an offered model today. The built-in list
  was measured on 2026-10-27 with a one-line ``claude -p --model <id>`` for each id,
  reading the model the API NAMED in its answer (``message.model`` of the ``assistant``
  events): all seven named themselves. (For a FULL id ``init.model`` only echoes the
  request and cannot tell; for a family ALIAS it is the CLI's own resolution, which is
  what keeps the list current — see ``ai_council_shared.host_claude``.) A subscription
  or a gateway can change after that; a refusal then arrives as the run's own FAILED
  state carrying the CLI's sentence, never as a silent other reviewer.
* It does not check an installation's list against its gateway: an id the gateway does
  not know fails the run at the gateway, with the gateway's words.
* It cannot tell an alias from a full id in an installation's list (``sonnet`` is legal
  syntax). The id enters every verdict's fingerprint, so an alias there makes verdicts
  of two different models compare equal; the setting's documentation says "full ids".
* It does not choose the second pass's model: that pass runs on the worker's own
  ``claude_model`` (``AI_COUNCIL_CLAUDE_MODEL``) and writes no prose a person reads.

## Why a stored value nobody offers is refused rather than replaced

Reviewing with the default instead would sign the project's findings with a reviewer
the project did not choose, and nothing on the page would say so. The refusal names
the value, what IS offered, and where to change it. That includes a project that chose
a Claude model before its installation moved to its own gateway.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ai_council_shared.agent_job_contract import DEFAULT_REVIEW_LANGUAGE, REVIEW_LANGUAGES
from ai_council_shared.host_claude import BUILT_IN_CLAUDE_MODELS

#: The key of the project settings blob this module reads and writes. The blob is
#: shared by every feature (ADR-035); nothing outside this section is ours.
SETTINGS_SECTION = "review"

#: The installation setting that names the models on offer — said by every refusal
#: about it, because whoever reads the refusal is an operator editing ``.env``.
REVIEW_MODELS_SETTING = "AI_COUNCIL_REVIEW_MODELS"


@dataclass(frozen=True)
class ReviewModel:
    """One model a project may choose: the id the CLI and the fingerprint read, and the
    name a person picks from."""

    id: str
    label: str


#: The models offered when the installation names none — FULL ids, never aliases. The
#: id enters every verdict's fingerprint; an alias (``sonnet``) is "the latest of that
#: family", a moving pointer that would make a verdict taken in September and one taken
#: in December compare equal. The FIRST is the default: the latest Sonnet the CLI runs —
#: Sonnet by the owner's decision of 2026-09-24, the latest by the gate that holds the
#: list to the CLI (``ai_council_shared.host_claude``). Measured on the API 2026-10-27
#: (see the module docstring).
#:
#: The list itself lives in `ai_council_shared.host_claude` because the AI chat offers
#: the same installation models; two copies of it would drift.
BUILT_IN_REVIEW_MODELS: tuple[ReviewModel, ...] = tuple(
    ReviewModel(id=model_id, label=label)
    for model_id, label in BUILT_IN_CLAUDE_MODELS
)


class ReviewModelsSettingError(ValueError):
    """``AI_COUNCIL_REVIEW_MODELS`` cannot be read as a list of models.

    Raised at startup, so the service does not come up on it: an installation that asked
    for its gateway's models and silently got the built-in Claude list would fail every
    review at the gateway, far from the line that caused it.
    """


@dataclass(frozen=True)
class ReviewerOffer:
    """The models this installation offers a project, in the order a person sees them.

    The FIRST is the default — the reviewer of a project that chose none. One list, not
    a list and a separately configured default, so the two cannot disagree.
    """

    models: tuple[ReviewModel, ...]

    def __post_init__(self) -> None:
        if not self.models:
            msg = "an installation must offer at least one review model"
            raise ValueError(msg)

    @property
    def default(self) -> str:
        """The model a project that chose none is reviewed by."""
        return self.models[0].id

    @property
    def ids(self) -> tuple[str, ...]:
        """Every offered id, in the order offered."""
        return tuple(model.id for model in self.models)

    @classmethod
    def built_in(cls) -> ReviewerOffer:
        """What an installation that names no models offers: `BUILT_IN_REVIEW_MODELS`."""
        return cls(models=BUILT_IN_REVIEW_MODELS)

    @classmethod
    def from_pairs(cls, pairs: Iterable[tuple[str, str]], *, source: str) -> ReviewerOffer:
        """The offer a model list from ANOTHER system names (the host CLI's settings).

        The same rules `from_setting` applies to the installation variable — a
        non-empty id, no whitespace in it, each id once — with ``source`` naming where
        the list came from in every refusal. An empty label falls back to the id.

        Refused, never repaired: an id with a space cannot be a full id, and two
        spellings of one model would make verdicts of two models compare equal in the
        fingerprint. A caller that keeps a previous offer on failure must catch
        :class:`ReviewModelsSettingError`; an empty list is a refusal too, because the
        installation then named no model at all.
        """
        models: list[ReviewModel] = []
        for raw_id, raw_label in pairs:
            model_id = str(raw_id).strip()
            label = str(raw_label).strip()
            if not model_id:
                msg = f"{source} names no model id"
                raise ReviewModelsSettingError(msg)
            if any(char.isspace() for char in model_id):
                msg = (
                    f"{source}: the model id {model_id!r} contains whitespace — write it "
                    "exactly as the model gateway names it"
                )
                raise ReviewModelsSettingError(msg)
            if any(model.id == model_id for model in models):
                msg = f"{source} lists the model {model_id!r} twice"
                raise ReviewModelsSettingError(msg)
            models.append(ReviewModel(id=model_id, label=label or model_id))
        if not models:
            msg = f"{source} offers no model"
            raise ReviewModelsSettingError(msg)
        return cls(models=tuple(models))

    @classmethod
    def from_setting(cls, text: str) -> ReviewerOffer:
        """The offer ``AI_COUNCIL_REVIEW_MODELS`` names, or the built-in one when it is empty.

        The format is ``id=Label`` entries separated by commas; the label is optional
        and defaults to the id. Only the FIRST ``=`` of an entry separates, so a label
        may carry one. Refused, naming the variable: an empty entry (a stray comma) or
        an id with whitespace / listed twice (the rules live in :meth:`from_pairs`).
        """
        if not text.strip():
            return cls.built_in()
        pairs: list[tuple[str, str]] = []
        for raw in text.split(","):
            entry = raw.strip()
            if not entry:
                msg = (
                    f"{REVIEW_MODELS_SETTING} has an empty entry in {text!r} — remove the "
                    "stray comma"
                )
                raise ReviewModelsSettingError(msg)
            model_id, _, label = (part.strip() for part in entry.partition("="))
            pairs.append((model_id, label))
        return cls.from_pairs(pairs, source=REVIEW_MODELS_SETTING)


@dataclass(frozen=True)
class ReviewSettings:
    """The reviewer a project chose: the model, and the language it writes in.

    The model has no default of its own: which one a project that chose none gets is the
    installation's (`ReviewerOffer.default`), not this class's.
    """

    model: str
    language: str = DEFAULT_REVIEW_LANGUAGE


class UnusableReviewSettingsError(ValueError):
    """A review setting names a model or a language this installation does not offer."""


def checked(*, model: object, language: object, offer: ReviewerOffer) -> ReviewSettings:
    """``model`` and ``language`` as settings, or a refusal naming what is not offered.

    The ONE rule for what may be stored and what may be read: a value refused on the way
    in cannot be read back, and a value that could be written can always be read.
    """
    if not isinstance(model, str) or model not in offer.ids:
        msg = (
            f"the review model {model!r} is not offered on this installation; choose one "
            f"of {', '.join(offer.ids)}"
        )
        raise UnusableReviewSettingsError(msg)
    if not isinstance(language, str) or language not in REVIEW_LANGUAGES:
        msg = (
            f"the review language {language!r} is not offered; choose one of "
            f"{', '.join(sorted(REVIEW_LANGUAGES))}"
        )
        raise UnusableReviewSettingsError(msg)
    return ReviewSettings(model=model, language=language)


def read_review_settings(
    project_settings: Mapping[str, object], offer: ReviewerOffer,
) -> ReviewSettings:
    """The project's reviewer, from its settings blob and its installation's offer.

    No section, or a section that leaves a key out, means the default for that key —
    the project has not chosen. A value that IS there and is not offered is refused
    (`UnusableReviewSettingsError`), never replaced: see the module docstring.
    """
    section = project_settings.get(SETTINGS_SECTION)
    if section is None:
        return ReviewSettings(model=offer.default)
    if not isinstance(section, Mapping):
        msg = f"the project's review settings are not an object: {section!r}"
        raise UnusableReviewSettingsError(msg)
    return checked(
        model=section.get("model", offer.default),
        language=section.get("language", DEFAULT_REVIEW_LANGUAGE),
        offer=offer,
    )


def as_section(settings: ReviewSettings) -> dict[str, str]:
    """The section a project's settings store for ``settings``."""
    return {"model": settings.model, "language": settings.language}
