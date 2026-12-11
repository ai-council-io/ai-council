"""The host's own ``claude`` configuration, read as DATA — never as settings.

A Claude Code user points the CLI at a subscription or a model gateway through the
``env`` block of ``~/.claude/settings.json`` (``ANTHROPIC_BASE_URL``,
``ANTHROPIC_AUTH_TOKEN``, ``ANTHROPIC_MODEL``, ``ANTHROPIC_DEFAULT_*_MODEL``, …).
Council's host processes spawn that same CLI, but two of them deliberately do NOT
load the settings hierarchy: ``--setting-sources ""`` keeps the operator's hooks and
``permissions.allow`` out of a job (measured — see
``knowledge/decision/62139503f13c4cf3a65b4b0b9c47dc23``). The price was that the
gateway configuration never reached the CLI either, so every background job asked
for ``claude-sonnet-5`` while the operator's own CLI ran their gateway's model.

This module is the one reader that closes that gap without reopening the hole: it
parses the ``env`` block as a JSON object and nothing else. ``hooks``,
``permissions`` and every other key are never read, so no shell command from the
file can run inside a Council job.

**What it does not do — read before relying on it.**

* It reads only what the operator NAMED in ``env``. It is not the gateway's model
  catalogue: an id the gateway serves but the settings never mention cannot be
  discovered here.
* It does not validate a model id against the endpoint. A typo reaches the gateway
  and fails there, with the gateway's own words.
* It does not watch the file. Each call re-reads it, so a change is seen on the next
  spawn/request — never sooner.
* ``AI_COUNCIL_*`` keys in the file's ``env`` are dropped from
  :meth:`HostClaudeSettings.child_environment`. They identify the operator to
  Council's own systems; a job already carries its own scoped credential, and an
  ambient one would act as the wrong user.

A missing file is not an error (the CLI would run without it); a malformed one is
reported once and read as empty, never raised — the jobs are one-shot and must not
fail on a file the CLI itself ignores.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

#: Points the reader at a settings file that is not the CLI's default. Operators
#: need it when the worker's ``HOME`` differs from the CLI's; tests need it to stay
#: away from the machine's real configuration.
SETTINGS_PATH_ENV = "AI_COUNCIL_CLAUDE_SETTINGS_PATH"

#: The CLI's own override for its configuration directory.
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"

#: The env keys that name a model the CLI runs, in the order a person should see
#: them. ``ANTHROPIC_MODEL`` is the CLI's default; the ``ANTHROPIC_DEFAULT_*``
#: entries are what the ``opus``/``sonnet``/``haiku`` aliases resolve to; the
#: subagent model is a model the CLI also runs. Distinct non-empty values, in this
#: order, are :attr:`HostClaudeSettings.models`.
MODEL_KEYS: tuple[str, ...] = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)

#: The models offered when an installation names none. FULL ids, never aliases: an
#: alias (``sonnet``) is "the latest of that family", a moving pointer. The FIRST is
#: the default. Two readers share this one list — the code reviewer's offer
#: (``review_service.domain.review_settings``) and the AI chat's
#: (``claude_bridge.chat_models``) — because both answer the same question ("which
#: models does this CLI run") and two copies would drift.
#:
#: Order is a rule, not taste: each family's latest model comes before its older ones,
#: and the first entry is the latest Sonnet. "Latest" is what the installed CLI resolves
#: the family alias to, and ``tests/unit/test_shared/
#: test_the_built_in_models_keep_up_with_the_cli.py`` asks the CLI and fails when this
#: list lags it — on 2026-10-20 it did, and every project that had chosen no chat model
#: ran Sonnet 5 instead of Sonnet 5.5 with nothing saying so. Older ids stay offered:
#: a project may have chosen one, and dropping it would refuse that project's runs.
BUILT_IN_CLAUDE_MODELS: tuple[tuple[str, str], ...] = (
    ("claude-sonnet-5-5", "Sonnet 5.5"),
    ("claude-opus-5-5", "Opus 5.5"),
    ("claude-fable-5-2", "Fable 5.2"),
    ("claude-fable-5-1", "Fable 5.1"),
    ("claude-haiku-5-5", "Haiku 5.5"),
    ("claude-sonnet-5", "Sonnet 5"),
    ("claude-opus-5", "Opus 5"),
    ("claude-haiku-4-5-20251001", "Haiku 4.5"),
)

#: Council's own variables never travel from the operator's settings into a job.
_COUNCIL_PREFIX = "AI_COUNCIL_"


def settings_path(environ: Mapping[str, str] | None = None) -> Path:
    """The settings file the CLI itself would read.

    ``AI_COUNCIL_CLAUDE_SETTINGS_PATH`` first (an explicit operator choice, and the
    test seam), then ``$CLAUDE_CONFIG_DIR/settings.json``, then
    ``~/.claude/settings.json`` — the same order ``claude`` documents.
    """
    env = os.environ if environ is None else environ
    explicit = (env.get(SETTINGS_PATH_ENV) or "").strip()
    if explicit:
        return Path(explicit)
    config_dir = (env.get(CONFIG_DIR_ENV) or "").strip()
    if config_dir:
        return Path(config_dir) / "settings.json"
    return Path.home() / ".claude" / "settings.json"


@dataclass(frozen=True)
class HostClaudeSettings:
    """The part of a host's ``~/.claude/settings.json`` a spawned CLI needs.

    ``env`` holds only string values: every other JSON type is a settings shape the
    CLI interprets itself and is none of a job's business.
    """

    path: Path
    env: Mapping[str, str] = field(default_factory=dict)
    #: Why the file could not be read as a settings object; "" when it was read or
    #: simply absent. Carried rather than logged so a caller with a better place to
    #: say it (the worker's start-up line) can.
    problem: str = ""

    @property
    def models(self) -> tuple[str, ...]:
        """The models the operator named, distinct, in :data:`MODEL_KEYS` order."""
        seen: list[str] = []
        for key in MODEL_KEYS:
            value = (self.env.get(key) or "").strip()
            if value and value not in seen:
                seen.append(value)
        return tuple(seen)

    def primary_model(self, fallback: str) -> str:
        """``ANTHROPIC_MODEL`` when the operator named one, else ``fallback``.

        The fallback is the caller's decision, not this module's: a worker keeps its
        long-standing default, while an installation that named nothing here must not
        silently acquire a model from a library.
        """
        named = (self.env.get("ANTHROPIC_MODEL") or "").strip()
        return named or fallback

    def child_environment(self, environ: Mapping[str, str] | None = None) -> dict[str, str]:
        """What to hand a spawned ``claude``: the file's env, minus Council's keys.

        The process's own environment is applied LAST, so an operator who exported a
        variable deliberately (or the distribution's ``agent-job-worker.env``) beats
        the file. That is the same precedence the CLI itself uses.
        """
        base = os.environ if environ is None else environ
        child = {
            key: value
            for key, value in self.env.items()
            if not key.startswith(_COUNCIL_PREFIX)
        }
        child.update(base)
        return child


def read_host_claude_settings(
    path: Path | None = None, *, environ: Mapping[str, str] | None = None,
) -> HostClaudeSettings:
    """Read ``path`` (or :func:`settings_path`) as a settings file.

    Never raises: a missing file is the ordinary "no CLI configuration" case, and a
    malformed one is reported in ``problem`` with an empty ``env``.
    """
    target = path if path is not None else settings_path(environ)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return HostClaudeSettings(path=target)
    except (OSError, ValueError) as exc:
        logger.warning("host_claude: cannot read %s: %s", target, exc)
        return HostClaudeSettings(path=target, problem=f"{type(exc).__name__}: {exc}")
    if not isinstance(raw, dict):
        return HostClaudeSettings(
            path=target, problem="the settings file does not hold a JSON object",
        )
    block = raw.get("env")
    if block is None:
        return HostClaudeSettings(path=target)
    if not isinstance(block, dict):
        return HostClaudeSettings(
            path=target, problem="the settings file's 'env' is not a JSON object",
        )
    env = {str(key): value for key, value in block.items() if isinstance(value, str)}
    return HostClaudeSettings(path=target, env=env)


__all__ = [
    "BUILT_IN_CLAUDE_MODELS",
    "CONFIG_DIR_ENV",
    "MODEL_KEYS",
    "SETTINGS_PATH_ENV",
    "HostClaudeSettings",
    "read_host_claude_settings",
    "settings_path",
]
