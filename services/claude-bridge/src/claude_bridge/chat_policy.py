"""The AI Chat's per-session policy — one object, three coupled decisions.

A chat session's posture is NOT just a system prompt. It is the triple

    (system prompt, permission decider, additional readable directories)

and the three must move together. The prompt is the FIRST refusal point: told
"you cannot run mutating commands", the model declines without ever calling a
tool, and the user sees a flat refusal. The decider is the SECOND: it denies what
the model does attempt. Loosen only the prompt and every promise ends in a
permission denial; loosen only the decider and the model keeps refusing on its
own. :class:`ChatPolicy` exists so that the two cannot drift apart — everything
that distinguishes one posture from another is a field on it.

Profiles
--------
``analyst`` — the historical read-only surface. Inspects the project, drafts SQL
and fixes as TEXT, writes nothing but documents into its scratch directory.

``operator`` — a TRUSTED session with an UNRESTRICTED shell. The grant
``project_feature/<project>/chat/operate`` is a decision that this user is
trusted to run arbitrary commands, so Bash is not gated at all: shell variables,
command substitution, pipes, and any binary are permitted. That is the only
coherent way to allow an authenticated request — ``KEY=$(jq -r .k ~/.f); curl -H
"Authorization: Bearer $KEY" …`` — because once command substitution is allowed a
per-command allow-list cannot bound it (``curl https://x/$(rm -rf y)`` is also "a
curl"). The real boundary for an operator is therefore the OS, not this string
parser (see the ``chat_permission`` module docstring on sandboxing).

Consequences the operator grant accepts, deliberately: the project checkout is a
disposable per-session clone, so a full shell can edit / ``git push`` / delete it
(pointless — nothing persists — but not blocked); and a prompt-injected operator
session that ingested untrusted web text could be steered into arbitrary host
commands. Grant ``operate`` only to users trusted at that level, and sandbox the
bridge for untrusted-prompt deployments. The analyst profile keeps the read-only
gate (inspection only), unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ChatProfile = Literal["analyst", "operator"]

ANALYST: ChatProfile = "analyst"
OPERATOR: ChatProfile = "operator"


@dataclass(frozen=True)
class FriendlyProject:
    """A project the chat may READ alongside the current one (see ADR-051).

    ``path`` is the host-resolved checkout root, handed to the vendor CLI via
    ``--add-dir``. Knowledge is never written here — that always targets the
    current project.
    """

    project_id: str
    name: str
    path: str


@dataclass(frozen=True)
class ChatPolicy:
    """Everything that differs between chat postures, in one place."""

    profile: ChatProfile = ANALYST
    # Per-session writable directory, outside the project tree. The ONLY path
    # the model may write to, in either profile.
    scratch_dir: str = ""
    # Internal hosts an administrator re-opened for mutating requests (``host``
    # or ``host:port``) — e.g. a Jira reached through a local tunnel.
    allowed_internal_hosts: frozenset[str] = field(default_factory=frozenset)
    # The project this session is about. Knowledge writes are pinned to it.
    current_project_id: str = ""
    current_project_name: str = ""
    friendly: tuple[FriendlyProject, ...] = ()

    @property
    def allows_remote_writes(self) -> bool:
        """May issue non-GET/HEAD requests and request bodies to external hosts.

        Distinct from :attr:`allows_shell` on purpose: this names the "act on
        remote systems" capability that drives the system prompt and the
        analyst-path curl gate. It currently coincides with the operator profile,
        but the two are separate concepts.
        """
        return self.profile == OPERATOR

    @property
    def allows_shell(self) -> bool:
        """May run an UNRESTRICTED shell — any command, shell variables, command
        substitution, pipes, arbitrary binaries.

        This is the operator's defining capability and the reason the Bash gate
        does not apply to it (:func:`claude_bridge.chat_permission._is_allowed_bash`
        short-circuits when set). It is a TRUST decision about the user, not a
        syntactic gate: once ``$(...)`` is permitted the flat token allow-list can
        no longer bound the command, so operator Bash is effectively unbounded and
        the real boundary is the OS. The analyst profile never gets it.
        """
        return self.profile == OPERATOR

    @property
    def can_write_scratch(self) -> bool:
        """May write files (Write/Edit/…) inside :attr:`scratch_dir`."""
        return bool(self.scratch_dir)

    @property
    def allows_downloads(self) -> bool:
        """May write a fetched body to a file (``curl -o`` / ``wget -O``).

        Requires both the operator profile and a scratch directory: the download
        has to land somewhere that is not the project. When scratch is disabled
        the profile stays ``operator`` (remote mutations still work) and only the
        download channel is unavailable — degrading the whole profile because a
        directory is missing would silently take the Jira use-case down with it.
        """
        return self.allows_remote_writes and self.can_write_scratch


__all__ = ["ANALYST", "OPERATOR", "ChatPolicy", "ChatProfile", "FriendlyProject"]
