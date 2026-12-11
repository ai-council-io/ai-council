"""Tests for the shared workflow error-shaping helpers.

Two audiences, two shapes: an operator reading a log wants the transport status
code, a user reading a chat bubble wants the sentence.
"""
from __future__ import annotations

import pytest
from orchestrator_service.failure_messages import (
    activity_reason,
    clone_failure_message,
    credential_failure_hint,
    human_reason,
    review_checkout_refusal,
)
from temporalio.exceptions import ApplicationError


def _wrapped(message: str) -> Exception:
    """An ActivityError-shaped exception whose cause carries ``message``."""
    outer = Exception("Activity task failed")
    outer.__cause__ = Exception(message)
    return outer


class TestActivityReason:
    def test_prefers_the_cause_over_temporals_wrapper(self) -> None:
        # "Activity task failed" tells an operator nothing.
        assert activity_reason(_wrapped("real problem")) == "real problem"

    def test_falls_back_to_the_exception_itself(self) -> None:
        assert activity_reason(Exception("bare")) == "bare"

    def test_keeps_a_workflow_authored_explanation(self) -> None:
        """The other direction: when the WORKFLOW wraps an anonymous activity
        failure to explain it (``raise ApplicationError(...) from exc``), the
        explanation is the outer exception. Preferring the cause here would
        print "Activity task failed" — the very thing this helper exists to
        avoid."""
        explained = ApplicationError(
            "scan worker on queue 'ai-council-scan-dotnet-fw' did not answer",
        )
        explained.__cause__ = Exception("Activity task failed")
        assert "did not answer" in activity_reason(explained)

    def test_a_workflow_level_failure_reaches_the_activitys_own_sentence(
        self,
    ) -> None:
        """Two hops, not one — measured on the live path 2026-09-10.

        A caller that awaits a WORKFLOW result rather than an activity result
        gets one wrapper more than this helper used to walk::

            WorkflowFailureError("Workflow execution failed")
              -> ActivityError("Activity task failed")
                   -> ApplicationError("Council could not build the review …")

        Taking exactly one `__cause__` lands on the MIDDLE link, which is the
        anonymous wrapper this helper exists to skip. The first live run of
        `review_local_changes` therefore told its caller "the review clone
        could not be asked: Activity task failed", while the activity had
        already composed the whole sentence — the URL, git's own words, and
        "Nothing was reviewed".

        The failure is not that the review failed. It is that the cause was in
        our hand and destroyed one hop from the person who needed it.
        """
        real = ApplicationError(
            "Council could not build the review checkout: could not fetch "
            "https://example.test/x.git: fatal: could not read Username. "
            "Nothing was reviewed",
        )
        activity_failed = Exception("Activity task failed")
        activity_failed.__cause__ = real
        workflow_failed = Exception("Workflow execution failed")
        workflow_failed.__cause__ = activity_failed

        reason = activity_reason(workflow_failed)

        assert "could not read Username" in reason, (
            f"the activity's own sentence did not survive two wrappers; got: "
            f"{reason!r}"
        )
        assert reason != "Activity task failed"

    def test_a_chain_of_anonymous_wrappers_still_answers_something(self) -> None:
        """The control on the other side, and it is what stops "walk to the
        bottom" from being the fix.

        Walking to the DEEPEST cause unconditionally would prefer whatever sits
        at the end of the chain even when nothing there carries a message. The
        rule is "the first link that says something", so a chain of anonymous
        wrappers must still fall back rather than return an empty string.
        """
        innermost = Exception("")
        middle = Exception("Activity task failed")
        middle.__cause__ = innermost
        outer = Exception("Workflow execution failed")
        outer.__cause__ = middle

        assert activity_reason(outer).strip() != ""

    def test_an_empty_application_error_still_uses_its_cause(self) -> None:
        empty = ApplicationError("")
        empty.__cause__ = Exception("the real problem")
        assert activity_reason(empty) == "the real problem"


class TestHumanReason:
    def test_unwraps_a_grpc_error_repr(self) -> None:
        raw = (
            "GRPCError: (<Status.FAILED_PRECONDITION: 9>, "
            "'no agent connected for vm_id=vm-1', None)"
        )
        assert human_reason(_wrapped(raw)) == "no agent connected for vm_id=vm-1"

    def test_handles_a_double_quoted_message(self) -> None:
        raw = 'GRPCError: (<Status.UNAVAILABLE: 14>, "agent-gateway is down", None)'
        assert human_reason(_wrapped(raw)) == "agent-gateway is down"

    def test_leaves_a_plain_message_alone(self) -> None:
        assert human_reason(_wrapped("budget exhausted")) == "budget exhausted"

    def test_leaves_an_unrecognised_shape_alone(self) -> None:
        # Never lose information to a regex that did not match.
        raw = "GRPCError: something unexpected"
        assert human_reason(_wrapped(raw)) == raw

    def test_log_form_keeps_the_status_code(self) -> None:
        raw = (
            "GRPCError: (<Status.FAILED_PRECONDITION: 9>, "
            "'no agent connected for vm_id=vm-1', None)"
        )
        assert "FAILED_PRECONDITION" in activity_reason(_wrapped(raw))


class TestCredentialFailureHint:
    """Whose problem is it? Three worlds, three different owners."""

    def test_dead_grant_sends_the_user_to_reconnect(self) -> None:
        hint = credential_failure_hint(
            "forge_reauth_required:gitlab:refresh token rejected (invalid_grant)",
            retry="run the analysis again",
        )
        assert "re-authorised" in hint
        assert "Settings" in hint

    def test_forge_outage_sends_the_operator_to_the_service(self) -> None:
        # The 2026-07-23 shape: forge-service out of file descriptors.
        hint = credential_failure_hint(
            "forge GetPushCredential failed: UNKNOWN: Internal Server Error",
            retry="run the analysis again",
        )
        assert "forge-service" in hint
        # Must NOT send the user hunting a healthy connection.
        assert "re-authorised" not in hint

    def test_transport_failure_is_also_an_outage(self) -> None:
        assert "forge-service" in credential_failure_hint(
            "forge GetPushCredential failed: UNAVAILABLE: connection refused",
            retry="run the analysis again",
        )

    def test_unconnected_owner_points_at_the_forge_settings(self) -> None:
        hint = credential_failure_hint(
            "user not connected", retry="run the analysis again",
        )
        assert "project owner" in hint
        assert "forge-service" not in hint


class TestCloneFailureMessage:
    def test_without_a_credential_error_it_is_just_the_reason(self) -> None:
        message = clone_failure_message(
            subject="Clone of project p-1",
            reason="git clone failed (exit=128): repository not found",
            retry="run the analysis again",
        )
        assert message == (
            "Clone of project p-1 failed: "
            "git clone failed (exit=128): repository not found"
        )
        assert "Root cause" not in message

    def test_a_credential_failure_outranks_gits_auth_shaped_symptom(self) -> None:
        """The 2026-07-23 failure, as a user should have read it.

        git says "could not read Username", which reads like a broken GitLab
        connection. It was not: the credential mint never answered because
        forge-service was down, and the repo was therefore reached anonymously.
        """
        message = clone_failure_message(
            subject="Project root preparation for project p-1",
            reason=(
                "northwind: git fetch failed (exit=128): fatal: could not read "
                "Username for 'https://gitlab.example.com': No such device or address"
            ),
            credential_error=(
                "northwind: forge GetPushCredential failed: UNKNOWN: "
                "Internal Server Error"
            ),
            retry="run the analysis again",
        )
        lines = message.splitlines()
        # The symptom is kept — it is still the literal failure.
        assert lines[0].startswith("Project root preparation for project p-1 failed:")
        assert "could not read Username" in lines[0]
        # …but the cause is named, and it is the credential mint.
        assert lines[1].startswith("Root cause:")
        assert "Internal Server Error" in lines[1]
        assert "without authentication" in lines[1]
        # …and the reader is told what to do about it.
        assert lines[2].startswith("Next step:")
        assert "forge-service" in lines[2]


class TestTheRetryVerbBelongsToTheRoad:
    """One hint, two roads, and the action is not the same action.

    `credential_failure_hint` used to end all three of its sentences with "run
    the analysis again". That was correct while analyze was the only caller and
    became wrong the moment the reviewer reused it: a person reading a review
    refusal is told to press a button that is not on their page, and the hint
    reads as authoritative because it names the right SYSTEM.

    The parameter is required rather than defaulted, which is the point — a
    third road cannot inherit the wrong verb by saying nothing.
    """

    def test_the_two_roads_do_not_share_a_sentence(self) -> None:
        """Read off the helper rather than restated.

        Collapsing the parameter back to a constant fails here without anyone
        maintaining a list of what the sentences say.
        """
        error = "forge GetPushCredential failed: UNAVAILABLE: connection refused"

        analysis = credential_failure_hint(error, retry="run the analysis again")
        review = credential_failure_hint(error, retry="run the review again")

        assert analysis != review
        assert "run the analysis again" in analysis
        assert "run the review again" in review
        # The owner is the same in both — only the action differs.
        assert "forge-service" in analysis
        assert "forge-service" in review

    def test_every_world_carries_the_road_s_own_verb(self) -> None:
        """All three hints, not just the one that happened to be tested.

        The defect this prevents is a hint that takes the parameter and then
        ignores it on one branch — which reads correctly at two call sites and
        is wrong at the third.
        """
        for error in (
            "forge_reauth_required:gitlab:invalid_grant",
            "forge GetPushCredential failed: UNAVAILABLE: refused",
            "user not connected",
        ):
            hint = credential_failure_hint(error, retry="run the review again")
            assert "run the review again" in hint, error
            assert "analysis" not in hint, error


class TestReviewCheckoutRefusal:
    """The reviewer's cause 6, composed once for both paths that produce it.

    The activity raises it when a transient failure has exhausted its attempts;
    the workflow returns it when the failure was settled. One composer, so the
    reader cannot tell — and must not need to tell — which path they are on.
    """

    def test_without_a_credential_error_it_is_the_git_reason_alone(self) -> None:
        message = review_checkout_refusal(reason="no fetch")

        assert message == (
            "Council could not build the review checkout: no fetch. "
            "Nothing was reviewed"
        )
        assert "Root cause" not in message

    def test_a_credential_outage_outranks_gits_auth_shaped_symptom(self) -> None:
        """The 2026-07-23 shape, on the review road.

        git reports `could not read Username`, which reads as a dead GitLab
        grant. It was not: the mint never answered, so the repository was
        reached anonymously and a private remote refused. Naming the mint as the
        cause is the difference between "reconnect your GitLab" and "restart
        forge-service".
        """
        message = review_checkout_refusal(
            reason=(
                "git fetch failed (exit=128): fatal: could not read Username "
                "for 'https://forge.example'"
            ),
            credential_error=(
                "forge GetPushCredential unreachable at forge-service:50059: "
                "gaierror: [Errno -3] Temporary failure in name resolution"
            ),
        )
        lines = message.splitlines()

        assert lines[0].startswith("Council could not build the review checkout:")
        assert "could not read Username" in lines[0]
        assert lines[1].startswith("Root cause:")
        assert "without authentication" in lines[1]
        assert lines[2].startswith("Next step:")
        assert "forge-service" in lines[2]
        assert "run the review again" in lines[2]
        assert "analysis" not in message


class TestOnlyARefusalIsBlamedOnTheCredential:
    """keycloak, 2026-09-29: two review runs failed on the network and both blamed the credential.

    !53281 could not open a connection to github.com; !53284's fetch hung until Council's own
    five-minute ceiling. Both refusals said the root cause was forge credentials being unavailable
    and sent the reader to Settings → Git Forges, where nothing was wrong. A missing credential has
    exactly one way to fail a read: the forge answers the anonymous request and refuses it
    (`could not read Username`, `Repository not found`, 401, 403). Nothing else — no connection, a
    stall, a transfer cut short — is its doing. The mint's failure is still a fact of the attempt,
    so it keeps a line of its own, saying what it can and cannot explain.
    """

    _MINT = (
        "forge GetPushCredential failed: FAILED_PRECONDITION: the GitHub App installation "
        "165778124 cannot reach keycloak/keycloak — install the GitHub App on keycloak to push, "
        "open pull requests or comment there; reading a public repository needs no installation"
    )

    def test_the_measured_refusal_names_the_network_and_who_repairs_it(self) -> None:
        message = review_checkout_refusal(
            reason=(
                "could not fetch https://github.com/keycloak/keycloak.git: fatal: unable to "
                "access 'https://github.com/keycloak/keycloak.git/': Failed to connect to "
                "github.com:443 after 134409 ms: Could not connect to server"
            ),
            credential_error=self._MINT,
        )
        lines = message.splitlines()

        # git's own words stay first: they are still the literal failure.
        assert "Failed to connect to github.com:443" in lines[0]
        assert lines[1].startswith("Root cause:")
        assert "could not connect to the forge" in lines[1]
        assert lines[2].startswith("Next step:")
        assert "network" in lines[2]
        assert "Settings" not in lines[2], "the forge connection is not what failed"
        assert "run the review again" in lines[2]
        # The mint's own sentence is kept whole, on its own line, and said not to be the cause.
        assert self._MINT in lines[3]
        assert "explains only a refusal" in lines[3]
        assert "Root cause: forge credentials were unavailable" not in message

    @pytest.mark.parametrize(
        "said",
        [
            "Could not resolve host: gl.example",
            "Temporary failure in name resolution",
            "Failed to connect to gl.example port 443 after 3 ms: Couldn't connect to server",
            "Connection timed out after 300001 milliseconds",
            "connect to gl.example port 443: Connection refused",
            "connect to gl.example port 443: Network is unreachable",
            "connect to gl.example port 443: No route to host",
        ],
    )
    def test_every_way_git_says_no_connection_was_made(self, said: str) -> None:
        """One case per wording, so dropping any one from the list turns exactly its case red."""
        message = clone_failure_message(
            subject="Project root preparation for project p-1",
            reason=(
                "git fetch failed (exit=128): fatal: unable to access "
                f"'https://gl.example/x.git/': {said}"
            ),
            credential_error="forge GetPushCredential failed: UNKNOWN: Internal Server Error",
            retry="run the analysis again",
        )

        assert "Root cause: forge credentials were unavailable" not in message, said
        assert "could not connect to the forge" in message, said
        assert "run the analysis again" in message, said
        assert "Internal Server Error" in message, "the mint's failure is kept, not dropped"

    def test_a_refusal_among_the_failures_keeps_the_credential_as_the_cause(self) -> None:
        """A branch pass joins several git failures into one reason. When the forge answered one
        of them with a refusal, the anonymous request is what it refused."""
        message = clone_failure_message(
            subject="Reading the branches of repo from its forge",
            reason=(
                "git ls-remote failed: fatal: could not read Username for 'https://gl.example': "
                "terminal prompts disabled; git fetch failed: fatal: unable to access "
                "'https://gl.example/x.git/': Failed to connect to gl.example port 443 after "
                "3 ms: Connection refused"
            ),
            credential_error="forge GetPushCredential failed: UNAVAILABLE: forge-service is down",
            retry="re-read the branches",
        )

        assert "Root cause: forge credentials were unavailable" in message
        assert "could not connect to the forge" not in message

    def test_the_measured_stall_names_the_network_not_the_credential(self) -> None:
        """!53284: Council's own ceiling stopped a fetch the dead network never finished."""
        message = review_checkout_refusal(
            reason=(
                "could not fetch https://github.com/keycloak/keycloak.git: git fetch timed out "
                "after 299.3173551460495s"
            ),
            credential_error=self._MINT,
        )
        lines = message.splitlines()

        assert lines[1].startswith("Root cause:")
        assert "did not finish" in lines[1]
        assert lines[2].startswith("Next step:")
        assert "network" in lines[2]
        assert "Settings" not in lines[2]
        assert "run the review again" in lines[2]
        assert self._MINT in lines[3]
        assert "Root cause: forge credentials were unavailable" not in message

    @pytest.mark.parametrize(
        "said",
        [
            "git fetch timed out after 300s",
            "Operation timed out after 1800s: aborted by orchestrator",
        ],
    )
    def test_every_way_council_says_a_git_stalled(self, said: str) -> None:
        message = clone_failure_message(
            subject="Project root preparation for project p-1",
            reason=f"git fetch failed: {said}",
            credential_error="forge GetPushCredential failed: UNKNOWN: Internal Server Error",
            retry="run the analysis again",
        )

        assert "did not finish" in message, said
        assert "Root cause: forge credentials were unavailable" not in message, said

    def test_a_failure_that_is_no_refusal_is_not_blamed_on_the_credential(self) -> None:
        """`early EOF`: the forge answered and the transfer was cut. A private repository refuses
        an anonymous request with a refusal, never by cutting a pack short — so git's line is the
        failure, and nothing is named as its cause that could not have caused it."""
        message = review_checkout_refusal(
            reason="git fetch failed (exit=128): fatal: early EOF",
            credential_error="forge GetPushCredential failed: UNAVAILABLE: refused",
        )
        lines = message.splitlines()

        assert "Root cause" not in message
        assert "Next step" not in message
        assert len(lines) == 2
        assert "UNAVAILABLE: refused" in lines[1], "the mint's failure is still a fact of the attempt"
        assert "explains only a refusal" in lines[1]

    @pytest.mark.parametrize(
        "said",
        [
            "fatal: could not read Username for 'https://gl.example': terminal prompts disabled",
            "remote: Repository not found.\nfatal: repository 'https://github.com/o/r.git/' not found",
            "fatal: Authentication failed for 'https://gl.example/x.git/'",
            "remote: HTTP Basic: Access denied",
            "fatal: unable to access 'https://gl.example/x.git/': The requested URL returned error: 403",
            "fatal: unable to access 'https://gl.example/x.git/': The requested URL returned error: 401",
            "remote: The project you were looking for could not be found or you don't have permission to view it.",
            "remote: Invalid username or password.",
            "fatal: unable to access 'https://gl.example/x.git/': The requested URL returned error: 404",
            "fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights",
        ],
    )
    def test_every_way_a_forge_refuses_an_anonymous_read_blames_the_credential(self, said: str) -> None:
        """One case per refusal wording, so dropping any one from the list turns exactly its case red."""
        message = clone_failure_message(
            subject="Project root preparation for project p-1",
            reason=f"git fetch failed (exit=128): {said}",
            credential_error="forge GetPushCredential failed: UNAVAILABLE: forge-service is down",
            retry="run the analysis again",
        )

        assert "Root cause: forge credentials were unavailable" in message, said
        assert "forge-service" in message.splitlines()[-1], said

    def test_without_a_credential_failure_nothing_is_added(self) -> None:
        """git's line says what broke; the extra lines exist to stop a credential being blamed,
        and there is none to stop here."""
        message = review_checkout_refusal(
            reason="could not fetch https://gl.example/x.git: Could not resolve host: gl.example",
        )

        assert "Root cause" not in message
        assert len(message.splitlines()) == 1
