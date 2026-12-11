"""Nothing ambient may answer a forge auth challenge before the JIT token.

ADR-024/025: every forge git operation authenticates with a short-lived token
minted for that operation, handed to git through a one-line helper that reads
the secret from the subprocess environment. The guarantee has two halves and
the second was missing from the clone path.

``git`` collects EVERY configured ``credential.helper`` and asks them in order,
stopping at the first that answers. ``-c credential.helper=…`` APPENDS to that
list, so an ambient helper — ``store``, ``osxkeychain``, ``libsecret``, a
corporate wrapper — is asked FIRST and the minted token is never reached. Two
consequences, both observed:

* **The wrong credential authenticates.** On 2026-08-05 a workspace task on the
  `ai_council` project died with ``HTTP Basic: Access denied`` while a freshly
  minted token proved good against the same repository seconds later: the host
  carried ``credential.helper store`` and ``~/.git-credentials`` answered first
  with a stale entry. Verified by injecting a deliberately INVALID token — the
  clone still succeeded, which is only possible if the token was never used.
* **The token lands on disk.** With ``store`` in the chain, a successful
  exchange is written to ``~/.git-credentials`` — precisely what the clone
  handler's docstring promises never happens ("never a token in a file on
  disk", because it is short-lived and belongs to one operation).

The fix is one empty value: ``-c credential.helper=`` clears everything
configured so far, so the helper appended after it is the only one git has.
``push.py`` already did this; ``clone_repo.py`` never did. Same contract, two
handlers, one of them right — which is exactly the asymmetry ADR-025 tells us
to mirror.
"""
from __future__ import annotations

import pytest


def _positions(argv: list[str], value_prefix: str) -> list[int]:
    return [i for i, a in enumerate(argv) if a.startswith(value_prefix)]


class TestTheHelperChainIsReset:
    """Asserted on the argv both handlers build, not on a comment."""

    def test_the_clone_clears_ambient_helpers_first(self) -> None:
        from council_agent.git_http import credential_helper_args  # noqa: PLC0415

        argv = credential_helper_args("oauth2", "s3cret")

        resets = _positions(argv, "credential.helper=")
        assert resets, "no credential.helper entry at all"
        # The FIRST credential.helper value must be the empty reset; anything
        # else means an ambient helper still gets asked before ours.
        first = argv[resets[0]]
        assert first == "credential.helper=", (
            f"first helper entry is {first!r} — an ambient helper answers first"
        )

    def test_our_helper_comes_after_the_reset(self) -> None:
        from council_agent.git_http import credential_helper_args  # noqa: PLC0415

        argv = credential_helper_args("oauth2", "s3cret")
        resets = _positions(argv, "credential.helper=")

        assert len(resets) == 2, f"expected reset + our helper, got {argv}"
        assert "AI_COUNCIL_GIT_TOKEN" in argv[resets[1]]

    def test_the_secret_never_reaches_argv(self) -> None:
        """The whole reason the helper reads from the environment: a token in
        ``argv`` is visible in ``ps`` to every user on the box."""
        argv = __import__(
            "council_agent.git_http", fromlist=["credential_helper_args"],
        ).credential_helper_args("oauth2", "s3cret-value")

        assert not any("s3cret-value" in a for a in argv)

    @pytest.mark.parametrize(
        ("user", "token"), [("", "t"), ("u", ""), ("", "")],
    )
    def test_a_public_repo_gets_no_helper_at_all(
        self, user: str, token: str,
    ) -> None:
        """Half a credential is not a credential. Emitting the reset alone would
        also disable the operator's ambient auth for a repo that legitimately
        relies on it."""
        from council_agent.git_http import credential_helper_args  # noqa: PLC0415

        assert credential_helper_args(user, token) == []


class TestBothCopiesAgree:
    """The agent keeps a local copy because the slim VM bundle must not depend
    on ``ai-council-shared`` — so the two must be pinned equal, exactly as
    ``resilient_git_http_args`` already is."""

    def test_shared_and_agent_build_the_same_argv(self) -> None:
        from ai_council_shared.git_http import (  # noqa: PLC0415
            credential_helper_args as shared_args,
        )
        from council_agent.git_http import (  # noqa: PLC0415
            credential_helper_args as agent_args,
        )

        assert shared_args("oauth2", "t") == agent_args("oauth2", "t")
        assert shared_args("", "") == agent_args("", "")


class TestEveryForgeGitPathUsesIt:
    """A builder nobody calls fixes nothing.

    Three call sites construct this prefix — the agent's clone and push, and the
    orchestrator's clone — and two of them had it wrong. Asserting on the source
    rather than on each argv is deliberate: the point is that no FOURTH call site
    can hand-roll it and be wrong again (the hand-maintained-registry rule).
    """

    @pytest.mark.parametrize(
        "module_path",
        [
            "services/council-agent/src/council_agent/handlers/clone_repo.py",
            "services/council-agent/src/council_agent/handlers/push.py",
            "services/orchestrator/src/orchestrator_service/activities/clone_repo.py",
        ],
    )
    def test_it_does_not_hand_roll_the_helper(self, module_path: str) -> None:
        import pathlib  # noqa: PLC0415

        root = pathlib.Path(__file__).resolve().parents[3]
        src = (root / module_path).read_text()

        assert "credential_helper_args" in src, (
            f"{module_path} does not use the shared builder"
        )
        # The literal helper body may appear only inside the builder itself.
        assert "echo password=$AI_COUNCIL_GIT_TOKEN" not in src, (
            f"{module_path} still hand-rolls the credential helper"
        )
