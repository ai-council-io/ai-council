"""An expired token must never be reported as the product's answer.

Companion to `test_the_smoke_survives_its_own_token_expiring.py`, which closes the
ANALYSIS POLL and says in its own docstring that the poll is the only place
covered. This file closes what that one names as out of scope: every other
authenticated call.

## The measurement that made it a defect rather than a worry

2026-09-09, a full `bash scripts/run-tests.sh e2e` on a healthy stand:

    access token TTL          10 min   (read from the JWT's own iat/exp)
    the run                   13-15 min
    smoke_reauth call sites   1, inside the analysis poll
    authenticated calls       55, across e2e-smoke.sh and two legs

    -> 16h review-supplied    401, and EIGHT assertions blamed review-service
    -> 17 cleanup             401 x3: two projects and one user left behind
    -> the same route, fresh token, one minute later:  200 with a healthy body

The failure is not that the token expires — that is the product's design
(ADR-028: short access token, refresh token for renewal). The failure is that the
gate reports its own inability to ask as the answer it got, which is the same
shape this gate exists to catch in the product.

## What `smoke_curl` must do, and what it must not

It runs the request, and only if the ANSWER is 401/403 does it re-issue the token
and try once more. A 401 means the request was refused before doing anything, so
the retry cannot duplicate work — that is why this is safe on POST and DELETE and
why the check is on the response rather than on a clock.

It must not swallow anything else: the body reaches stdout byte for byte, curl's
exit status is preserved, and the retry budget is bounded, because a gate that
re-authenticates without limit turns "auth is broken" into "the product is slow".
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SMOKE = REPO / "scripts" / "internal" / "e2e-smoke.sh"
INTERNAL = REPO / "scripts" / "internal"


def _drive(tmp_path: Path, script: str, *, reauths: str = "3") -> subprocess.CompletedProcess[str]:
    """Run `smoke_curl` from the real file against a scripted `curl` and login."""
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        BASE=http://stub
        AUTH="Authorization: Bearer first-token"
        SMOKE_ADMIN_EMAIL=admin@ai-council.local
        SMOKE_ADMIN_PASSWORD=admin
        SMOKE_REAUTHS_LEFT={reauths}
        # The same two files the smoke creates at login. Without them a refresh made
        # inside a command substitution has no way back, which is the defect the
        # substitution tests below exist for.
        SMOKE_TOKEN_FILE={tmp_path}/token
        SMOKE_REAUTH_BUDGET_FILE={tmp_path}/budget
        printf '%s' "first-token" > "$SMOKE_TOKEN_FILE"
        printf '%s' "{reauths}" > "$SMOKE_REAUTH_BUDGET_FILE"
        CALLS={tmp_path}/calls.txt
        : > "$CALLS"
        # The real functions, lifted from the script rather than copied: a copy is a
        # second source of truth that goes stale on the first edit.
        eval "$(sed -n '/^smoke_reauth()/,/^}}/p' {SMOKE})"
        eval "$(sed -n '/^smoke_curl()/,/^}}/p' {SMOKE})"
        {script}
    """))
    return subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )


def _world(*, accepts: str = "second-token") -> str:
    """A scripted `curl`. `accepts` names the ONLY token the stub answers 200 for.

    Parameterised rather than string-replaced: an earlier version swapped the
    condition text for `false`, which bash reads as `[ false ]` — a non-empty
    string, and therefore TRUE. The fixture then answered 200 to everything and
    the budget test measured nothing while looking green.
    """
    return _WORLD_TEMPLATE.replace("__ACCEPTS__", accepts)


_WORLD_TEMPLATE = r'''
curl() {
  local dump="" url="" out="" auth=""
  local -a rest=()
  while [ $# -gt 0 ]; do
    case "$1" in
      -D) dump="$2"; shift 2 ;;
      -o) out="$2"; shift 2 ;;
      -H) case "$2" in "Authorization: Bearer "*) auth="${2#Authorization: Bearer }" ;; esac
          rest+=("$1" "$2"); shift 2 ;;
      http*) url="$1"; rest+=("$1"); shift ;;
      *) rest+=("$1"); shift ;;
    esac
  done
  case "$url" in
    */auth/login)
      echo "$url|login" >> "$CALLS"
      printf 'HTTP/1.1 200 OK\r\n\r\n' > "${dump:-/dev/null}"
      # `smoke_reauth` asks with -w "\n%{http_code}" and splits the LAST line off as
      # the status, so a stand-in that prints only the body reads as a failed login.
      echo '{"access_token":"second-token"}'
      echo 200
      return 0 ;;
  esac
  echo "$url|$auth" >> "$CALLS"
  if [ "$auth" = "__ACCEPTS__" ]; then
    printf 'HTTP/1.1 200 OK\r\n\r\n' > "${dump:-/dev/null}"
    echo '{"ok":true}'
  else
    printf 'HTTP/1.1 401 Unauthorized\r\n\r\n' > "${dump:-/dev/null}"
    echo '{"detail":"Not authenticated"}'
  fi
  return 0
}
'''


class TestARefusedCallIsRetriedUnderAFreshToken:
    def test_the_caller_receives_the_answer_from_the_second_attempt(
        self, tmp_path: Path,
    ) -> None:
        """The defect itself: without this the caller reads the 401 body and asserts
        on it, which is how eight assertions blamed a healthy service."""
        proc = _drive(tmp_path, _world() + '\nsmoke_curl "$BASE/api/v1/thing"\n')

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert '{"ok":true}' in proc.stdout, proc.stdout
        assert "Not authenticated" not in proc.stdout, proc.stdout

    def test_it_logs_in_again_and_retries_exactly_once(self, tmp_path: Path) -> None:
        proc = _drive(tmp_path, _world() + '\nsmoke_curl "$BASE/api/v1/thing" >/dev/null\n'
                      'cat "$CALLS"\n')

        assert proc.stdout.splitlines() == [
            "http://stub/api/v1/thing|first-token",
            "http://stub/api/v1/auth/login|login",
            "http://stub/api/v1/thing|second-token",
        ], proc.stdout

    def test_the_refreshed_token_reaches_later_calls(self, tmp_path: Path) -> None:
        """`AUTH` is a plain variable read by 55 call sites; a refresh that does not
        outlive the call that triggered it buys one request and loses the rest."""
        proc = _drive(tmp_path, _world() + '\nsmoke_curl "$BASE/api/v1/a" >/dev/null\n'
                      'smoke_curl "$BASE/api/v1/b" >/dev/null\ncat "$CALLS"\n')

        assert proc.stdout.splitlines()[-1] == "http://stub/api/v1/b|second-token", proc.stdout


class TestTheRefreshSurvivesACommandSubstitution:
    """The shape the smoke actually uses, and the one the first version missed.

    Nearly every call site reads the answer: `BODY=$(smoke_curl …)`. A command
    substitution runs in a SUBSHELL, so a refresh that only assigns `AUTH` dies
    with it. Measured live against the real gateway on 2026-09-09, three calls
    with a dead token:

        call 1 -> 200 ; AUTH still "dead" ; budget still 9
        call 2 -> 200 ; AUTH still "dead" ; budget still 9
        call 3 -> 200 ; AUTH still "dead" ; budget still 9
        logins: 3

    Each call recovered on its own, so every assertion would have passed — while
    the gate re-authenticated on EVERY request and the bound it advertises could
    never decrement. The first test for this passed because it called the wrapper
    as a plain statement, which is the one shape the smoke rarely uses.
    """

    def test_one_login_serves_every_later_substitution(self, tmp_path: Path) -> None:
        proc = _drive(tmp_path, _world() + '\n'
                      'for i in 1 2 3; do c=$(smoke_curl "$BASE/api/v1/thing"); done\n'
                      'grep -c login "$CALLS"\n')

        assert proc.stdout.strip().splitlines()[-1] == "1", proc.stdout

    def test_the_budget_decrements_across_substitutions(self, tmp_path: Path) -> None:
        """Without this the bound is advertised and unenforced: a budget that lives
        only in the parent's variable is never spent by the subshell that spends it."""
        world = _world(accepts="no-token-is-ever-accepted")
        proc = _drive(tmp_path, world + '\n'
                      'for i in 1 2 3 4; do c=$(smoke_curl "$BASE/x"); done\n'
                      'grep -c login "$CALLS"\n', reauths="2")

        assert proc.stdout.strip().splitlines()[-1] == "2", proc.stdout


class TestItStaysOutOfTheWayOtherwise:
    def test_a_healthy_answer_is_passed_through_untouched(self, tmp_path: Path) -> None:
        proc = _drive(tmp_path, _world(accepts="first-token")
                      + '\nsmoke_curl "$BASE/api/v1/thing"\ncat "$CALLS"\n')

        assert '{"ok":true}' in proc.stdout, proc.stdout
        # One request, no login: nothing to recover from.
        assert "login" not in proc.stdout, proc.stdout

    def test_curl_s_own_exit_status_survives(self, tmp_path: Path) -> None:
        """Call sites read it (`|| true`, `|| echo "000"`); a wrapper that returns its
        own status turns an unreachable host into a silent empty answer."""
        world = 'curl() { printf "HTTP/1.1 000\\r\\n\\r\\n" > /dev/null; return 7; }\n'
        proc = _drive(tmp_path, world + 'smoke_curl "$BASE/x"; echo "rc=$?"\n')

        assert "rc=7" in proc.stdout, proc.stdout

    def test_the_retry_budget_is_bounded(self, tmp_path: Path) -> None:
        """A gate that re-authenticates forever turns "auth is broken" into "the
        product is slow" — the reasoning the analysis poll already carries."""
        # No token is ever accepted, so every attempt is refused and the only bound
        # on the logins is the budget itself.
        world = _world(accepts="no-token-is-ever-accepted")
        proc = _drive(tmp_path, world + '\nsmoke_curl "$BASE/x" >/dev/null\n'
                      'smoke_curl "$BASE/x" >/dev/null\nsmoke_curl "$BASE/x" >/dev/null\n'
                      'smoke_curl "$BASE/x" >/dev/null\ngrep -c login "$CALLS"\n',
                      reauths="2")

        assert proc.stdout.strip().endswith("2"), proc.stdout


class TestAReclaimThatDidNotHappenIsSaidOutLoud:
    """`-o /dev/null` plus `|| true` made a refused DELETE byte-identical to a
    successful one. Measured cost: eight `smoke-test*` projects from several runs,
    found by hand on 2026-09-09 and removed by hand. Same shape as the cleanup
    `|| true` in the push leg fixed the same day — a cleanup recording neither the
    outcome nor the attempt."""

    @staticmethod
    def _reclaim(tmp_path: Path, status: str) -> str:
        driver = tmp_path / "d.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -uo pipefail
            warn() {{ echo "WARN: $*"; }}
            eval "$(sed -n '/^smoke_note_reclaim()/,/^}}/p' {SMOKE})"
            smoke_note_reclaim "project p1" "{status}"
        """))
        proc = subprocess.run(  # noqa: S603
            ["bash", str(driver)], capture_output=True, text=True, timeout=30, check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return proc.stdout

    def test_a_refused_reclaim_names_what_was_left_behind(self, tmp_path: Path) -> None:
        out = self._reclaim(tmp_path, "401")

        assert "could not reclaim" in out, out
        assert "project p1" in out, out

    def test_a_deleted_thing_is_silent(self, tmp_path: Path) -> None:
        assert self._reclaim(tmp_path, "204") == ""

    def test_an_already_absent_thing_is_silent(self, tmp_path: Path) -> None:
        """404 is the goal state, not a failure — warning on it would train the reader
        to skim past the warnings that matter."""
        assert self._reclaim(tmp_path, "404") == ""

    def test_a_transport_failure_is_not_silent(self, tmp_path: Path) -> None:
        """`|| echo 000` is what the call sites substitute when curl itself fails."""
        assert "could not reclaim" in self._reclaim(tmp_path, "000")


class TestNoAuthenticatedCallBypassesIt:
    """The registry half. `smoke_curl` is worth nothing if the next author writes
    `curl -H "$AUTH"` beside it, and 55 existing sites are exactly the population
    that teaches them to."""

    def test_no_script_sends_the_admin_header_through_bare_curl(self) -> None:
        offenders: list[str] = []
        for script in sorted(INTERNAL.glob("*.sh")):
            for number, line in enumerate(script.read_text().splitlines(), 1):
                # Prose is not a call. The wrapper's own usage note names the header it
                # replaces, and a sweep that reads comments would report it forever.
                if line.lstrip().startswith("#"):
                    continue
                # The wrapper's own request is the one legitimate carrier, recognised
                # by the header dump only it writes. Naming it by shape rather than by
                # line number keeps the exemption true when the file moves.
                if '-D "$dump"' in line:
                    continue
                if '-H "$AUTH"' in line and "smoke_curl" not in line:
                    offenders.append(f"{script.name}:{number}: {line.strip()}")
        assert not offenders, (
            "these calls carry the admin token past the one place that can notice it "
            "died:\n" + "\n".join(offenders)
        )

    def test_the_sweep_would_notice_an_offender(self) -> None:
        """A registry gate that finds nothing reports perfect health, so prove the
        pattern is one this sweep can actually see."""
        probe = 'curl -s -o /dev/null -H "$AUTH" "$BASE/x"'
        assert '-H "$AUTH"' in probe and "smoke_curl" not in probe
        # …and the exemption is narrow: it fires only on the wrapper's own shape.
        assert '-D "$dump"' not in probe
