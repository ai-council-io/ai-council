"""A pipeline's exit status may not decide whether something is destroyed.

The MUST ("a pipeline's exit status must never gate a destructive action") was
enforced in exactly one place: `test_infrastructure/test_agent_reaper_script.py`,
which drives `council-agent-reap.sh` thoroughly and pins ONE script by path. The
convention's own survey — "~20 `… | grep -q …` sites under pipefail across 12
scripts, every one fail-safe except the reaper" — is a hand count with a date,
and nothing re-derives it. A new site whose inversion points at destruction would
ship exactly the way the 2026-08-10 one did.

## Why a pipeline is not a neutral test

`grep -q` exits on its FIRST match. The producer then takes EPIPE, and under
`set -o pipefail` that non-zero status becomes the PIPELINE's status — so a MATCH
reads as a MISS. It is a scheduling race with no input-size threshold.

Re-measured for this gate on the construct that was live in `recall-trigger.sh`,
match on line 1 of a four-line producer:

    inversions: 4 / 200 000        (~1 in 50 000)

A first run of 20 000 found ZERO and was reported as inconclusive rather than as
a refutation: at that rate the expected count is 0.4, so a zero there is the
instrument being underpowered, not the race being absent.

## What this gate flags, and why it over-approximates on purpose

"Does the inversion point at destruction?" is a judgement — the convention itself
decides its ~20 sites that way, one by one. What IS derivable is the shape the
convention's own grep-signature names: **a pipeline used as a condition whose
branch body reaches a destructive command.** That over-approximates: a branch may
contain an `rm` that runs on both paths, which is safe and would still be flagged.

That is deliberate. The population is tiny (measured below), the cost of a flag is
one human reading, and the cost of a miss is a live task's storage. A flagged site
that turns out safe is DECLARED in `_CLASSIFIED` with its reason, so the next
reader inherits the judgement instead of re-deriving it — the shape
`test_tenant_scope_contract/test_bare_company_id_is_classified.py` already uses
here. Weakening the predicate instead would be how the class comes back.

## Population, with the predicate stated at each step (2026-09-01)

    .sh files (excluding .git/node_modules/dist)          86
    ...with a destructive command                         49
    ...AND a pipeline used as a condition    23 scripts / 53 sites
    ...whose BRANCH BODY reaches destruction               1     -> fixed, see below

The one was `recall-trigger.sh:819`, `printf … | grep -qF`. It matched the
signature byte for byte and was NOT a violation of this rule: the `rm -f` in its
branch removes a per-iteration temp file that is removed unconditionally at the
end of the loop anyway (`:786` mktemp, `:821` in-branch, `:831` unconditional), so
the destruction was not gated by the pipeline in either direction. It was fixed on
the smaller true ground — the inversion delivers a repetition where the comment
above it promises a recollection — and the site now matches in-process.

## The blind spot of the FIRST version of this scan

It reported 9 hits, all false. `\\|[^\\n|]` matches the SECOND bar of `||`, so every
`[ -z "$a" ] || [ -d "$b" ]` looked like a pipeline, and JS inside a heredoc came
along too. Corrected to a bar that is neither half of `||` nor of `|&`, with
heredoc bodies blanked. Counting without reading the hits would have shipped nine
fabricated findings.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.repo_files import repo_files

_REPO_ROOT = Path(__file__).resolve().parents[3]

#: A real pipe: a `|` that is neither half of `||` nor of `|&`.
_REAL_PIPE = re.compile(r"(?<!\|)\|(?!\|)(?!&)")

_CONDITION = re.compile(r"^([ \t]*)(?:if|elif|while|until)\s+(?:!\s+)?(.*)$")

#: Irreversible actions. `rm -rf`, container/volume removal, truncation, DROP,
#: a force-push, an unlink — the list the convention names.
_DESTRUCTIVE = re.compile(
    r"\brm\s+-[a-z]*[rf]\s|docker\s+(?:rm|volume\s+rm|system\s+prune)"
    r"|truncate\s|DROP\s+(?:TABLE|DATABASE)|push\s+.*--force|\bunlink\s",
    re.I,
)

#: Sites that match the shape and are SAFE, judged by DIRECTION, each with the
#: reason. Keyed by (script, a substring of the condition) rather than by line —
#: a line number moves whenever anything above it is edited, which would redden
#: this gate on unrelated changes and train people to re-stamp it without reading.
#: The condition text moves only when the condition itself changes, which is
#: exactly when the judgement should be made again.
#:
#: An entry here is a decision a reader can check, not a silencer: it must say why
#: the inversion cannot reach the destruction. The POPULATION is derived, so a new
#: site fails the build until somebody judges it — that is the whole mechanism.
_CLASSIFIED: dict[tuple[str, str], str] = {
    (
        "ee/infrastructure/smoke/project-by-link-leg.sh",
        '[[ ! "$BASE" =~ ^https?://(localhost|',
    ): (
        "The alternation is a Bash regular expression within [[ ... ]]. No command "
        "is piped, and a non-local API endpoint is refused before changing the stand."
    ),
    (
        "infrastructure/scripts/install-council-agent.sh",
        "docker info 2>/dev/null | grep -q sysbox-runc",
    ): (
        "Inverted, sysbox reads as ABSENT and the installer takes the conservative "
        "path — the convention's own audit judged this exact site the same way. The "
        "rm in the continuation clears the installer's own scratch, on both paths."
    ),
    (
        "scripts/internal/claude-home-isolation-leg.sh",
        "docker info 2>/dev/null | grep -q sysbox-runc",
    ): (
        "Same shape, same direction: inverted, the leg runs on the default runtime "
        "and says so — its own message records that mount semantics do not depend "
        "on sysbox. The rm removes a `mktemp -d` the leg created."
    ),
    (
        "scripts/distribution/validate-distribution.sh",
        "grep -vq 'ai-council-dist/'",
    ): (
        "Inverted, a non-dist image reference goes UNREPORTED — a false pass on a "
        "validator, which is a real cost and not a destructive one. The rm belongs "
        "to a `trap ... EXIT` over a `mktemp -d`, and runs whichever way the test "
        "goes."
    ),
    (
        "scripts/gen-proto.sh",
        "-name '__pycache__' -not -user",
    ): (
        "Inverted, the script skips its own explanatory error and proceeds to "
        "regenerate; the rm -rf targets generated proto output, which exists to be "
        "regenerated. The cost of the inversion is a confusing permission error "
        "instead of the clear one the guard was added to print."
    ),
    (
        "infrastructure/scripts/install-council-agent.sh",
        "grep -q 'mtu = [0-9]",
    ): (
        "A path-MTU probe. Inverted, the suggestion is missed and the loop tries "
        "the next host or falls back to a default — the destruction later in this "
        "function is the installer's own scratch, unrelated to the probe."
    ),
    (
        "infrastructure/scripts/install-council-agent.sh",
        "grep -q 'bytes from'",
    ): (
        "The reply probe beside it, same direction: inverted, the loop keeps "
        "probing further hosts. More work, never destruction."
    ),
}


def _shell_scripts() -> list[Path]:
    """The same walk as its sibling gates, so a broken glob reddens all of them."""
    return sorted(p for p in repo_files("*.sh"))


def _without_heredocs(text: str) -> list[str]:
    """Lines with heredoc BODIES blanked — they are another language's syntax.

    Without this, `if (!fs.existsSync(a) || !fs.existsSync(b))` inside an embedded
    node script reads as a shell condition containing a pipe.
    """
    out: list[str] = []
    terminator: str | None = None
    for line in text.splitlines():
        if terminator is not None:
            out.append("")
            if line.strip() == terminator:
                terminator = None
            continue
        out.append(line)
        m = re.search(r"<<-?\s*'?([A-Za-z_][A-Za-z0-9_]*)'?", line)
        if m:
            terminator = m.group(1)
    return out


def _reachable_from(lines: list[str], index: int, _indent: str) -> str:
    """Everything reachable after the condition, to the end of the enclosing FUNCTION.

    This window was widened TWICE, and both times a control caught the miss.

    First it stopped at the branch's own `fi` — but the 2026-08-10 incident puts
    the destruction in the CONTINUATION, past the `fi`, so a body-only scan is
    green over the defect this gate exists for.

    Then it stopped at the enclosing BLOCK, and that was still too narrow. The
    real reaper reads:

        for kid in ...; do
            if printf ... | grep -q ...; then known=1; break; fi
        done                      <- a block-scoped scan stops HERE
        ...
        rm -rf "$store"           <- and the destruction is out here

    **The synthetic control did not catch that, because I wrote it to the shape my
    own implementation had** — the `rm` sat inside the same loop. Only replaying
    the historical shape into the REAL script found it: the one control in this
    file whose author is not the author of the scan.

    Function scope over-approximates (an unrelated `rm` later in the same function
    counts), which is why `_CLASSIFIED` exists and why the population is printed.
    """
    end = len(lines)
    for j in range(index + 1, len(lines)):
        if re.match(r"^\}", lines[j]):
            end = j
            break
    else:
        end = min(index + 200, len(lines))
    return "\n".join(lines[index + 1 : end])


def pipeline_gated_destruction(text: str) -> list[str]:
    """`line N: <condition>` for each pipeline-condition that can reach destruction."""
    lines = _without_heredocs(text)
    found: list[str] = []
    for i, line in enumerate(lines):
        m = _CONDITION.match(line)
        if m is None or not _REAL_PIPE.search(m.group(2)):
            continue
        if _DESTRUCTIVE.search(_reachable_from(lines, i, m.group(1))):
            found.append(f"line {i + 1}: {m.group(2).strip()[:90]}")
    return found


# --- controls, planted deliberately -------------------------------------------

_VIOLATION = """#!/usr/bin/env bash
set -euo pipefail
live=$(docker ps -q)
for d in /var/lib/store/*; do
  if printf '%s\\n' "$live" | grep -q "$(basename "$d")"; then
    continue
  fi
  rm -rf "$d"
done
"""

_SAFE_OR_LIST = """#!/usr/bin/env bash
set -euo pipefail
if [ -z "$prev" ] || [ ! -d "$prev" ]; then
  rm -rf "$scratch"
fi
"""

_SAFE_NO_DESTRUCTION = """#!/usr/bin/env bash
set -euo pipefail
if printf '%s' "$seen" | grep -qF -- "$x"; then
  echo "already seen"
fi
"""


def test_a_planted_reaper_shape_is_caught() -> None:
    """The positive control — the 2026-08-10 incident's exact shape."""
    assert pipeline_gated_destruction(_VIOLATION) == [
        'line 5: printf \'%s\\n\' "$live" | grep -q "$(basename "$d")"; then'
    ]


def test_an_or_list_is_not_a_pipeline() -> None:
    """The negative control that the first version of this scan failed.

    `[ -z "$a" ] || [ ! -d "$b" ]` destroys in its branch and contains bars. It is
    not a pipeline, and reading it as one produced nine fabricated findings.
    """
    assert pipeline_gated_destruction(_SAFE_OR_LIST) == []


def test_a_pipeline_that_gates_nothing_destructive_is_not_flagged() -> None:
    """The second negative control: the shape alone is not the offence.

    Without this, a gate could flag every `| grep -q` in the tree, look thorough,
    and condemn ~53 sites the convention has already judged fail-safe.
    """
    assert pipeline_gated_destruction(_SAFE_NO_DESTRUCTION) == []


def test_the_walk_finds_scripts_that_destroy() -> None:
    """A floor against a collapsed derivation — necessary, NOT sufficient.

    It separates zero from something. It is blind to under-collection by
    construction, because the left-hand number comes from the same walk: a live
    gate here once carried `_MIN_TRACKERS = 5`, found 5 documents of 7, and stayed
    green over 359 invisible closures. The controls above are what prove the
    predicate discriminates.
    """
    scripts = _shell_scripts()
    assert len(scripts) > 40, f"the .sh walk collapsed to {len(scripts)} files"
    destroy = [p for p in scripts if _DESTRUCTIVE.search(p.read_text(encoding="utf-8"))]
    assert len(destroy) > 20, (
        f"only {len(destroy)} scripts appear to destroy anything — the destructive "
        "pattern is not matching, and every assertion below is vacuous"
    )


def test_every_classified_site_is_still_a_site() -> None:
    """A classification outlives its site silently, and then waves the NEXT one through.

    `_CLASSIFIED` is matched by substring, so an entry whose line was rewritten keeps
    excusing whatever pipeline later lands in that script with the same words. The
    context.sh entry did exactly that: its exclude test stopped reaching anything
    destructive, then was replaced by `hook_is_excluded` (2026-09-28), and the entry
    stayed. Each entry must name a site the walk still flags.
    """
    stale = stale_classifications()
    assert not stale, "classified sites the walk no longer flags — remove them:\n  " + "\n  ".join(stale)


def stale_classifications(*, absent_is_stale: bool = False) -> list[str]:
    """The classified sites the walk no longer flags.

    A script this tree does not hold is skipped unless `absent_is_stale`: some sites live in
    scripts that never leave the internal repository, whose own tests ask with it set.
    """
    stale = []
    for script, cond in _CLASSIFIED:
        path = _REPO_ROOT / script
        if not path.exists() and not absent_is_stale:
            continue
        found = pipeline_gated_destruction(path.read_text(encoding="utf-8")) if path.exists() else []
        if not any(cond in f for f in found):
            stale.append(f"{script}: {cond}")
    return stale


@pytest.mark.parametrize("path", _shell_scripts(), ids=lambda p: p.name)
def test_no_pipeline_gates_a_destructive_action(path: Path) -> None:
    rel = path.relative_to(_REPO_ROOT).as_posix()
    classified = [cond for (script, cond) in _CLASSIFIED if script == rel]
    found = [
        f
        for f in pipeline_gated_destruction(path.read_text(encoding="utf-8"))
        if not any(cond in f for cond in classified)
    ]
    assert not found, (
        f"{rel} lets a pipeline decide a destructive action: {found}. `grep -q` "
        "exits on its first match, the producer takes EPIPE, and `pipefail` turns "
        "that MATCH into a MISS — measured at ~1 in 50 000, which is dormant for "
        "weeks and then fires. Match in-process (`case`, `[[ == ]]`, `mapfile`), "
        "and give an irreversible action a second oracle. If the inversion "
        "genuinely cannot reach the destruction, add the site to _CLASSIFIED with "
        "that reason."
    )
