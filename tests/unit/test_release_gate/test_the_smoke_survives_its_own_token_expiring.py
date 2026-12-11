"""An expired admin token must be reported as an expired token, and nothing else (AF-258).

The smoke takes one admin JWT in section 3 and every later section reuses it. On the default
target — `SMOKE_REPO_PATH=/projects/ai_council`, the whole repository — the analysis in section 13
runs for minutes and the token expires DURING the poll. Reproduced twice on 2026-08-20.

The run dying is recoverable. What made this worth a gate is what the run SAID: a 401 body carries
no `status` field, so the poll read `'?'`, checked it against the status vocabulary, and reported
`unknown status '?'` — a defect of the API. Seven red lines, none of them about what happened, and
a reader sent to look at the wrong service.

    the failure           the token expired
    the report            "the API returned a status outside its own vocabulary"
    what a reader does    spends an hour on the analysis pipeline

`run-tests.sh e2e` cannot see any of this: it substitutes a small fixture that finishes in about
seventeen seconds, so the token always outlives the poll. **The defect is visible only on the path
the file itself calls the debugging one — and on a customer's large repository, where the gate
matters most.** So a green wrapper run is not evidence here, and this file exists to be evidence
that does not need a live stack for minutes.

## What is executed here and what is not

`smoke_reauth` is driven for real: extracted verbatim from the script and run with `curl` replaced,
so its behaviour on each answer the login endpoint can give is observed rather than asserted about.

The poll's own recovery branch is checked STRUCTURALLY — it lives inline inside section 13, which
cannot be entered without the preceding twelve sections and a live stack. That check is weaker and
says so where it is read; the executed proof of the whole path is a smoke run whose analysis budget
outlives the token, which is a live-stack matter and is NOT performed by this file.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SMOKE = REPO_ROOT / "scripts" / "internal" / "e2e-smoke.sh"

#: Pulls the function out of the real file rather than copying it into the test. A copy is a
#: second source of truth that goes stale the first time somebody edits the script.
_EXTRACT = """eval "$(sed -n '/^smoke_reauth()/,/^}/p' %s)" """


def _drive(tmp_path: Path, login_code: str, login_body: str) -> tuple[int, str]:
    """Run the real `smoke_reauth` against a scripted login endpoint; return (rc, AUTH after)."""
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -u\n"
        'BASE="http://stub"\n'
        'SMOKE_ADMIN_EMAIL="a@b.c"\n'
        'SMOKE_ADMIN_PASSWORD="pw"\n'
        'TOKEN="stale"\n'
        'AUTH="Authorization: Bearer stale"\n'
        "curl() {\n"
        f"  printf '%s\\n%s' '{login_body}' '{login_code}'\n"
        "}\n"
        + (_EXTRACT % SMOKE) + "\n"
        "smoke_reauth\n"
        'rc=$?\n'
        'echo "RC=$rc"\n'
        'echo "AUTH=$AUTH"\n',
    )
    out = subprocess.run(  # noqa: S603
        ["bash", str(driver)],  # noqa: S607
        capture_output=True, text=True, timeout=60, check=False,
    ).stdout
    rc = int(next(line[3:] for line in out.splitlines() if line.startswith("RC=")))
    auth = next(line[5:] for line in out.splitlines() if line.startswith("AUTH="))
    return rc, auth


def test_a_fresh_token_replaces_the_stale_one(tmp_path: Path) -> None:
    rc, auth = _drive(tmp_path, "200", '{"access_token": "fresh"}')

    assert rc == 0
    assert auth == "Authorization: Bearer fresh", (
        "44 later call sites read $AUTH, so re-issuing has to land there and not only in $TOKEN"
    )


def test_a_refused_login_does_not_pretend_to_have_recovered(tmp_path: Path) -> None:
    """The opposite input. A version that always returns 0 would pass the test above."""
    rc, auth = _drive(tmp_path, "401", '{"detail": "bad credentials"}')

    assert rc == 1
    assert auth == "Authorization: Bearer stale", "a failed re-login must not touch the header"


def test_a_200_carrying_no_token_is_a_failure_too(tmp_path: Path) -> None:
    """The fail-open shape: the endpoint answered, the answer was useless.

    Treating this as success would set `AUTH` to `Bearer ` and turn one clear 401 into a run
    where every later section fails for a reason nobody can read — which is the defect this
    whole block exists to remove, reintroduced one level down.
    """
    rc, auth = _drive(tmp_path, "200", '{"user": {"email": "a@b.c"}}')

    assert rc == 1
    assert auth == "Authorization: Bearer stale"


def test_the_poll_reads_the_http_code_and_guards_its_own_report() -> None:
    """Structural, and weaker than the three above — the reason is in the module docstring.

    Two properties, both of which were absent when AF-258 was found: the poll has to SEE the
    status code (without it a 401 arrives at the vocabulary check as `'?'`), and the timeout
    branch must not fire after the auth branch has already reported, or one event prints two red
    blocks with the louder one wrong.
    """
    source = SMOKE.read_text(encoding="utf-8")
    poll = source[source.index("13. Analysis"):]

    assert 'w "\\n%{http_code}"' in poll, (
        "the analysis poll does not capture the HTTP status, so an expired token reaches the "
        "vocabulary check as a missing `status` field and is reported as an API defect"
    )
    assert "smoke_reauth" in poll, "the poll never tries to re-issue the token"
    assert '"$VOCAB_BROKEN" -eq 0 ] && [ "$AUTH_DEAD" -eq 0 ]' in poll, (
        "the timeout branch is not guarded against the auth branch, so an expired token prints "
        "a second failure blaming a stuck pipeline"
    )


def test_a_token_offered_with_a_failing_status_is_not_taken(tmp_path: Path) -> None:
    """The status check has to be load-bearing, not decoration.

    Added because a mutation proved it was not: deleting the status check left every test above
    green, since a refusal body carries no `access_token` and the emptiness guard caught it
    anyway. Two guards, one of them never exercised — and an unexercised guard is deleted by the
    next reader as dead weight.

    This is the input that separates them: a body that LOOKS like a successful login arriving
    under a failing code. It is not hypothetical in kind — a proxy answering 502 with a cached
    body, or a gateway that echoes on error, produces exactly this shape, and taking that token
    would send every later section into 401 with the smoke insisting it had re-authenticated.
    """
    rc, auth = _drive(tmp_path, "502", '{"access_token": "from-a-failed-call"}')

    assert rc == 1, "a token from a non-200 answer must be refused, not used"
    assert auth == "Authorization: Bearer stale"
