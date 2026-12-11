"""Tests for the shared forge-HTTPS git hardening (resilient_git_http_args)."""
from __future__ import annotations

import pytest
from ai_council_shared.git_http import (
    REVOCATION_CHECK_REMEDY_HINT,
    is_permanent_remote_error,
    is_revocation_check_failure,
    is_transient_remote_error,
    resilient_git_http_args,
)


def test_pins_http_1_1_and_post_buffer() -> None:
    args = resilient_git_http_args()
    # Pairs of ``-c key=val`` — the HTTP/2-reset fix + the request buffer.
    assert args == [
        "-c", "http.version=HTTP/1.1",
        "-c", "http.postBuffer=524288000",
    ]


def test_is_valid_git_dash_c_flags() -> None:
    """Each value is a ``-c`` flag followed by a ``key=value`` token, so it can
    be spliced between ``git`` and the verb on any forge transfer."""
    args = resilient_git_http_args()
    assert len(args) % 2 == 0
    for i in range(0, len(args), 2):
        assert args[i] == "-c"
        assert "=" in args[i + 1]


#: Verbatim git stderr, measured on the Windows ``dotnet-fw`` worker,
#: release-2026-08-21-0111, 2026-08-24. The clone died after ~66 s — the
#: timeout of a certificate-revocation check that could not reach its server.
_SCHANNEL_CLONE_FAILURE = (
    "Cloning into 'C:\\scan\\57231fe6\\checkout'...\n"
    "fatal: unable to access 'https://gitlab.example.com/test/v2rayN.git/': "
    "schannel: server closed abruptly (missing close_notify)"
)

#: The same condition as curl names it — the only wording that says WHY.
#: Measured in the same container, same minute, via ``curl.exe`` without
#: ``--ssl-no-revoke``: five runs out of five.
_CURL_REVOCATION_FAILURE = (
    "curl: (35) schannel: next InitializeSecurityContext failed: "
    "CRYPT_E_REVOCATION_OFFLINE (0x80092013) - The revocation function was "
    "unable to check revocation because the revocation server was offline."
)


class TestRevocationCheckFailure:
    """The Windows TLS failure whose git wording names no cause at all.

    Only these two strings are recognised, and both were OBSERVED — see the
    knowledge note `knowledge/note/3a1a22c6c1e844c496d054ce3b51cea1` (schannel
    close_notify on clone = CRYPT_E_REVOCATION_OFFLINE). Patterns guessed by analogy are exactly how a
    classifier starts matching failures it was never measured against.
    """

    @pytest.mark.parametrize(
        "stderr", [_SCHANNEL_CLONE_FAILURE, _CURL_REVOCATION_FAILURE])
    def test_recognises_the_measured_wordings(self, stderr: str) -> None:
        assert is_revocation_check_failure(stderr)

    def test_is_case_insensitive(self) -> None:
        assert is_revocation_check_failure(_CURL_REVOCATION_FAILURE.upper())

    @pytest.mark.parametrize("stderr", [
        "",
        "fatal: Authentication failed for 'https://gitlab.example.com/'",
        "fatal: unable to access '...': SSL certificate problem: self signed certificate",
        "Host key verification failed.",
    ])
    def test_does_not_claim_unrelated_failures(self, stderr: str) -> None:
        assert not is_revocation_check_failure(stderr)

    def test_the_remedy_names_the_knob_and_where_it_must_live(self) -> None:
        """The reader is an operator at a customer site, not the author.

        The hint has to survive being read alone, pasted into a terminal — so it
        carries the config key, the env-var mechanism that actually reaches the
        container, and the trap that ``.env`` does not.
        """
        assert "http.schannelCheckRevoke" in REVOCATION_CHECK_REMEDY_HINT
        assert "GIT_CONFIG_" in REVOCATION_CHECK_REMEDY_HINT
        assert "environment:" in REVOCATION_CHECK_REMEDY_HINT

    def test_is_not_permanent_so_a_retry_still_runs(self) -> None:
        """The whole point of the 2026-08-24 measurement: this heals on retry.

        The first contact burns the revocation-check timeout; Windows then
        caches "revocation server offline" and the next attempt gets through.
        Classifying it permanent would restore the very failure being fixed.
        """
        assert not is_permanent_remote_error(_SCHANNEL_CLONE_FAILURE)
        assert is_transient_remote_error(_SCHANNEL_CLONE_FAILURE)


class TestTransientRemoteError:
    """One home for "is this worth retrying?", shared by every git caller."""

    @pytest.mark.parametrize("stderr", [
        "fatal: unable to access '...': Recv failure: Connection reset by peer",
        "fatal: unable to access '...': Could not resolve host: forge.example",
        "error: RPC failed; curl 56 GnuTLS recv error",
        "fetch-pack: unexpected disconnect while reading sideband packet\nearly EOF",
        "GnuTLS recv error (-110): The TLS connection was non-properly terminated.",
    ])
    def test_recognises_transport_blips(self, stderr: str) -> None:
        assert is_transient_remote_error(stderr)

    @pytest.mark.parametrize("stderr", [
        "",
        "remote: HTTP Basic: Access denied",
        "fatal: Remote branch nope not found in upstream origin",
    ])
    def test_leaves_caller_faults_alone(self, stderr: str) -> None:
        assert not is_transient_remote_error(stderr)

    def test_ssh_host_key_outranks_its_transient_co_symptom(self) -> None:
        """A host-key failure always co-occurs with a transient-looking line.

        Retrying it burns the budget and hides the cause — the 2026-06-22 clone
        incident. Permanence is checked FIRST, and this pins that precedence.
        """
        both = (
            "Host key verification failed.\n"
            "fatal: Could not read from remote repository."
        )
        assert is_permanent_remote_error(both)
        assert not is_transient_remote_error(both)
