#!/usr/bin/env bash
# The whole body is ONE compound command, closed on the last line together with `exit`:
# bash parses a `{ … }` group completely before running any of it, so an edit saved to this
# file while it runs (the e2e mode takes 35-40 minutes) cannot reach the run in progress —
# without the group, bash resumes from a stale byte offset in the new text. Held by
# tests/unit/test_release_gate/test_a_running_gate_is_not_cut_by_an_edit_of_its_file.py.
{
set -euo pipefail

# Test runner script
MODE="${1:-unit}"

# diagram-validator is the one service whose tests are not pytest (it is Node —
# ADR-054), and they are the ONLY tests that exercise the real mermaid parser. Left
# out of the runner they would be run when someone remembers, which is never.
run_diagram_validator_tests() {
    local dir
    dir="$(dirname "$0")/../services/diagram-validator"
    if [[ ! -d "$dir/node_modules" ]]; then
        echo "Skipping diagram-validator tests: run 'npm ci' in services/diagram-validator first" >&2
        return 0
    fi
    echo "Running diagram-validator (Node) tests..."
    (cd "$dir" && npm test)
}

# The repository the gate analyses. Resolved, not remembered: the fixture ships
# with the repo (scripts/internal/smoke-fixture) and is copied into the install's
# /projects mount, so `run-tests.sh e2e` needs no arguments and does not depend on
# which repositories a given machine happens to have.
#
# An explicit SMOKE_REPO_PATH still wins — that is how you point the gate at a
# remote install, or at a big tree on purpose.
# Where the install's /projects mount comes from on THIS host, or empty.
#
# Asked of the container rather than guessed, and written on the HOST side: the
# services mount /projects read-only (correctly — they analyse, they do not
# edit), so `docker cp` into it is refused.
projects_host_dir() {
    local cid host_dir
    cid=$(docker ps -q --filter "label=com.docker.compose.service=orchestrator" | head -n1)
    [ -n "$cid" ] || return 0
    host_dir=$(docker inspect "$cid" \
        --format '{{range .Mounts}}{{if eq .Destination "/projects"}}{{.Source}}{{end}}{{end}}')
    [ -n "$host_dir" ] && [ -d "$host_dir" ] && echo "$host_dir"
}

resolve_smoke_repo() {
    if [ -n "${SMOKE_REPO_PATH:-}" ]; then
        echo "Analysing $SMOKE_REPO_PATH (SMOKE_REPO_PATH)" >&2
        return 0
    fi
    local fixture
    fixture="$(cd "$(dirname "$0")/internal" && pwd)/smoke-fixture"
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "Cannot place the smoke fixture: no running orchestrator container," >&2
        echo "or it does not mount /projects from a directory this host can see." >&2
        echo "Either start the stack, or name a path the install can read:" >&2
        echo "  SMOKE_REPO_PATH=/projects/<repo> bash scripts/run-tests.sh e2e" >&2
        return 1
    fi
    local target_host="$host_dir/.ai-council-smoke"
    rm -rf "$target_host"
    mkdir -p "$target_host"
    cp -a "$fixture/." "$target_host/" || {
        echo "Could not write the smoke fixture into $target_host" >&2
        return 1
    }
    # The path the SERVICES see, which is what the API is given.
    export SMOKE_REPO_PATH="/projects/.ai-council-smoke"
    # …and the same tree as THIS host sees it, for the one leg that edits the analysed code:
    # 16r writes a module and watches it reach the graph. The services mount /projects
    # read-only, so the host side is the only way in; unset, that leg says it did not run.
    export SMOKE_REPO_HOST_PATH="$target_host"
    echo "Analysing the carried fixture ($target_host)" >&2
}

# A SECOND copy of the fixture, as a git repository, for the workspace leg.
#
# The analysed fixture stays a bare directory ON PURPOSE — a `local` project
# without `.git` is a supported shape and the gate covers it (see the fixture's
# README). A workspace TASK cannot use that shape at all: the local provider
# builds a git bundle from the working tree, so a task on a non-repo is
# abandoned before it starts with "agent: bundle build: not a git repository".
# That is how the workspace leg failed a release on 2026-08-20, having been
# developed against a project that happened to be cloned already.
#
# Two fixtures rather than one git fixture, because collapsing them would
# silently delete the no-git coverage the README asks for.
#
# Best-effort: on a remote install there is no host-side /projects to write, so
# the variable stays unset and the leg says it is skipping rather than failing.
prepare_workspace_fixture() {
    local fixture
    fixture="$(cd "$(dirname "$0")/internal" && pwd)/smoke-fixture"
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — the workspace leg will be skipped." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-git"
    rm -rf "$target_host"
    mkdir -p "$target_host"
    cp -a "$fixture/." "$target_host/" || {
        echo "Could not write the workspace fixture into $target_host" >&2
        return 0
    }
    # Identity is passed per-command: the gate must not depend on whoever runs
    # it having a git config, and must not write into theirs either.
    ( set -e
      cd "$target_host"
      git -c init.defaultBranch=main init -q
      git add -A
      git -c user.email=smoke@ai-council.local -c user.name="AI Council smoke" \
          commit -q -m "smoke fixture"
      # -M, not -b at init: on a git old enough to ignore init.defaultBranch the
      # branch already exists under another name, and the leg asks for `main`.
      git branch -M main
    ) || {
        echo "Could not make the workspace fixture a git repository." >&2
        return 0
    }
    export SMOKE_WORKSPACE_REPO_PATH="/projects/.ai-council-smoke-git"
    echo "Workspace leg will use the git fixture ($target_host)" >&2
}

# A THIRD copy of the fixture, as a git repository with LINES OF WORK, for section 16h.
#
# 16h asks the review road about lines: one nobody reviewed, one the graph never saw, the base,
# a line with no overlay yet, and a line a review can start a run on; the review-range leg asks
# what a review of a line COVERS. The analysed fixture has no lines at all (not a git tree, on
# purpose), so until 2026-09-23 every one of those assertions sat behind a declared skip that
# fired on every gate run — 16 of 16 logs on the development machine. The workspace fixture above
# is a git tree with `main` only, and its leg asks for exactly that.
#
# So a fixture of its own. Its HISTORY — which line is cut where, which is merged, where the base
# moves — is `build_review_lines_repo` in scripts/internal/review-lines-fixture.sh, the one
# definition the offline gate builds too; what each line is there for is written beside it.
#
# Best-effort, like the workspace fixture: without a host-side /projects the variable stays unset
# and 16h declares its skip, naming this variable.
prepare_review_lines_fixture() {
    local fixture
    fixture="$(cd "$(dirname "$0")/internal" && pwd)/smoke-fixture"
    # shellcheck source=scripts/internal/review-lines-fixture.sh
    source "$(dirname "$0")/internal/review-lines-fixture.sh"
    local host_dir rc
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16h will say it had no lines to ask about." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-lines"
    rm -rf "$target_host"
    mkdir -p "$target_host"
    cp -a "$fixture/." "$target_host/" || {
        echo "Could not write the review-lines fixture into $target_host" >&2
        return 0
    }
    # Plainly, never as a condition: bash suspends `set -e` inside one, and a history built
    # halfway would then be reported as built (the project's rule on multi-step steps).
    set +e
    ( set -e; build_review_lines_repo "$target_host" ) >&2
    rc=$?
    set -e
    if [ "$rc" != "0" ]; then
        echo "Could not make the review-lines fixture a git repository (exit $rc)." >&2
        return 0
    fi
    export SMOKE_REVIEW_LINES_REPO_PATH="/projects/.ai-council-smoke-lines"
    # The same fixture from the HOST side: 16h pushes a line into it after the analysis and
    # holds that one branch pass later review knows it (ADR-168, review-lines-leg.sh), and the
    # review-range leg reads the commits a review of each line must start from (ADR-169).
    export SMOKE_REVIEW_LINES_HOST_PATH="$target_host"
    echo "Section 16h will ask about the lines of $target_host" >&2
}

# Section 16zl (scripts/internal/fast-forward-leg.sh) builds a repository of its own and moves its
# main by a fast-forward, so it gets an EMPTY directory under the install's /projects rather than
# the lines fixture, whose history every later leg reads. The history is the leg's to build: one
# definition, beside the assertions that depend on it.
#
# Best-effort, like the fixtures above: without a host-side /projects the variables stay unset and
# 16zl declares its skip, naming them.
prepare_fast_forward_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zl will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-fast-forward"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zl" >&2
        return 0
    }
    export SMOKE_FAST_FORWARD_REPO_PATH="/projects/.ai-council-smoke-fast-forward"
    export SMOKE_FAST_FORWARD_HOST_PATH="$target_host"
}

# Section 16zze (scripts/internal/branch-writes-leg.sh) builds two sibling branches of its own, for
# the same reason as 16zl and in the same way: an EMPTY directory under the install's /projects.
prepare_branch_writes_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zze will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-branch-writes"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zze" >&2
        return 0
    }
    export SMOKE_BRANCH_WRITES_REPO_PATH="/projects/.ai-council-smoke-branch-writes"
    export SMOKE_BRANCH_WRITES_HOST_PATH="$target_host"
}

# Section 16zzl (scripts/internal/commit-reads-leg.sh) builds, moves and rebases a history of its own,
# for the same reason as 16zl and in the same way: an EMPTY directory under the install's /projects.
prepare_commit_reads_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zzl will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-commit-reads"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zzl" >&2
        return 0
    }
    export SMOKE_COMMIT_READS_REPO_PATH="/projects/.ai-council-smoke-commit-reads"
    export SMOKE_COMMIT_READS_HOST_PATH="$target_host"
}

# Section 16zzq (scripts/internal/revision-writes-leg.sh) writes an entry on main, edits it on main and on a
# branch, and merges the branch back, for the same reason as 16zzl and in the same way: an EMPTY directory
# under the install's /projects.
prepare_revision_writes_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zzq will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-revision-writes"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zzq" >&2
        return 0
    }
    export SMOKE_REVISION_WRITES_REPO_PATH="/projects/.ai-council-smoke-revision-writes"
    export SMOKE_REVISION_WRITES_HOST_PATH="$target_host"
}

# Section 16zzm (scripts/internal/defect-register-leg.sh) commits `Fixes <id>` for the defect it files and
# asks the register to name that commit (DF-7.5), so it builds a repository of its own, for the same reason as
# 16zl and in the same way: an EMPTY directory under the install's /projects.
prepare_defect_fix_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zzm will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-defect-fix"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zzm" >&2
        return 0
    }
    export SMOKE_DEFECT_FIX_REPO_PATH="/projects/.ai-council-smoke-defect-fix"
    export SMOKE_DEFECT_FIX_HOST_PATH="$target_host"
}

# Section 16zzp (scripts/internal/origin-line-leg.sh) builds two sibling branches of its own, for the same reason
# as 16zze and in the same way: an EMPTY directory under the install's /projects.
prepare_origin_line_fixture() {
    local host_dir
    host_dir=$(projects_host_dir)
    if [ -z "$host_dir" ]; then
        echo "No host-side /projects — section 16zzp will say it had nowhere to build its repository." >&2
        return 0
    fi
    local target_host="$host_dir/.ai-council-smoke-origin-line"
    rm -rf "$target_host"
    mkdir -p "$target_host" || {
        echo "Could not make $target_host for section 16zzp" >&2
        return 0
    }
    export SMOKE_ORIGIN_LINE_REPO_PATH="/projects/.ai-council-smoke-origin-line"
    export SMOKE_ORIGIN_LINE_HOST_PATH="$target_host"
}

# Prometheus alert rules, unit-tested with promtool against synthetic series.
# Needs no stack — only docker, for the promtool binary that ships in the image
# the install already runs.
run_alert_rule_tests() {
    local cfg
    cfg="$(cd "$(dirname "$0")/../infrastructure/configs" && pwd)"
    local image="prom/prometheus:v3.13.2"
    if ! command -v docker >/dev/null 2>&1; then
        echo "Skipping alert-rule tests: docker not available" >&2
        return 0
    fi
    # Expand on the host: the glob would reach promtool unexpanded (the path
    # exists only inside the container) and it does not glob.
    local files=()
    local f
    for f in "$cfg"/prometheus-rules-tests/*_test.yml; do
        [ -e "$f" ] || continue
        files+=("/cfg/prometheus-rules-tests/$(basename "$f")")
    done
    if [ "${#files[@]}" -eq 0 ]; then
        # Not a skip. An empty roster passing silently is how a gate stops being
        # one — the same failure this whole change is about.
        echo "FAIL: no alert-rule tests found under $cfg/prometheus-rules-tests" >&2
        return 1
    fi
    echo "Testing Prometheus alert rules (${#files[@]} file(s))..."
    docker run --rm --entrypoint promtool -v "$cfg:/cfg:ro" "$image" \
        test rules "${files[@]}"
}

# The hook tests again, under bash 3.2. A hook runs on a developer's machine through its
# `#!/bin/bash`, which on macOS is 3.2.57, and the unit suite runs it under this host's bash only
# (knowledge/note/893b15cadd584632b747ce2ec17ed39e). The interpreter comes out of the `bash:3.2`
# image through tests/unit/test_hooks/bash_3_2.py — the instrument the tests use — and goes first
# on PATH, so every `bash` a test starts is 3.2 while the host's tools stay. A test whose
# expectation 3.2 cannot meet by construction carries `beyond_bash_3_2` and sits this run out.
run_hook_tests_on_bash_3_2() {
    local root where bin rc=0
    root="$(cd "$(dirname "$0")/.." && pwd)"
    if ! command -v docker >/dev/null 2>&1; then
        echo "Skipping the hook tests under bash 3.2: docker not available — macOS's shell is NOT checked" >&2
        return 0
    fi
    where="$(mktemp -d "${TMPDIR:-/tmp}/ai-council-bash-3.2.XXXXXX")"
    bin="$(cd "$root" && uv run python -m tests.unit.test_hooks.bash_3_2 "$where")" || rc=$?
    if [ "$rc" -ne 0 ] || [ ! -x "$bin/bash" ]; then
        rm -rf -- "$where"
        echo "FAIL: bash 3.2 could not be taken out of its image (the line above says why)" >&2
        return 1
    fi
    echo "Running the hook tests under bash 3.2 (${PYTEST_WORKERS:-4} workers)..."
    (cd "$root" && PATH="$bin:$PATH" HOOK_TESTS_BASH=3.2 uv run pytest \
        tests/unit/test_hooks tests/integration/test_hooks_*.py \
        -m "not beyond_bash_3_2" -n "${PYTEST_WORKERS:-4}" --dist worksteal -q) || rc=$?
    rm -rf -- "$where"
    return "$rc"
}

# The hook program's own checks (council-hooks/, HK-2): formatting, clippy with L8's size limits
# (council-hooks/clippy.toml), and its tests — among them the ones that drive the bash hook
# libraries beside the program. On the host's cargo, whose version council-hooks/rust-toolchain.toml
# pins; half the machine's cores, as every run here takes at most. No cargo is a failure, not a
# skip: the program ships to developers' machines.
run_council_hooks_checks() {
    local root jobs rc=0
    root="$(cd "$(dirname "$0")/.." && pwd)"
    if ! command -v cargo >/dev/null 2>&1; then
        echo "FAIL: cargo is not installed, and the hook program (council-hooks/) is checked with it." \
             "Install Rust with rustup (https://rustup.rs); council-hooks/rust-toolchain.toml pins the version." >&2
        return 1
    fi
    jobs=$(( $(nproc 2>/dev/null || echo 2) / 2 ))
    [ "$jobs" -ge 1 ] || jobs=1
    echo "Checking the hook program (council-hooks/, ${CARGO_BUILD_JOBS:-$jobs} jobs)..."
    (cd "$root/council-hooks" && export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-$jobs}" \
        && cargo fmt --check \
        && cargo clippy --locked --all-targets -- -D warnings \
        && cargo test --locked) || rc=$?
    # The two roads of one install are compared here, on ONE machine (HK-7.50): a checkout built by
    # the loader against an archive Council served. That harness is Python — a served tarball built
    # by the same producers the release uses — so this one pytest file belongs to the program's gate
    # and not only to whoever remembers to run it: a divergence between the roads reaches the other
    # reader on a stranger's machine.
    # Only once the crate is clean: a failed step stops the leg (the test that says so reads this).
    if [ "$rc" -eq 0 ]; then
        (cd "$root" && uv run --frozen pytest -q \
            tests/unit/test_hooks/test_the_two_install_roads_leave_the_same_report.py) || rc=$?
    fi
    return "$rc"
}

case "$MODE" in
    unit)
        # In parallel (pytest-xdist, KC-2.25): the unit suite is the release gate's slowest stage
        # (23 642 tests, 1 895 s serially on 2026-09-23). PYTEST_WORKERS is a fixed number and
        # deliberately not `auto`: several sessions share one machine, and `auto` takes every core.
        # PYTEST_WORKERS=0 runs serially. Development runs stay narrow — only the tests that read
        # what changed — and need no workers.
        # --dist worksteal, not the default `load`: a dozen tests drive a smoke leg through a bash
        # driver for 60-116 s each, and `load` hands the tail out in consecutive runs, so one
        # worker ran them while three sat idle. Measured on tests/unit/test_release_gate/
        # (696 tests, -n 4, alternated): load 881 s and 851 s, worksteal 635 s and 680 s.
        echo "Running unit tests (${PYTEST_WORKERS:-4} workers)..."
        uv run pytest tests/unit/ -v -n "${PYTEST_WORKERS:-4}" --dist worksteal \
            --cov=packages --cov=services --cov-report=term-missing
        run_diagram_validator_tests
        ;;
    alerts)
        # The alert-rule leg on its own. It exists as a mode so that the unit
        # suite can trigger THIS implementation rather than grow a second one:
        # on 2026-09-10 a pytest caller ran its own copy of the promtool cases
        # from a different directory, passed, and the e2e gate failed on the
        # same rules. One implementation, two triggers.
        run_alert_rule_tests
        ;;
    hooks-bash32)
        # The hook tests under bash 3.2. The release gate runs it right after `unit` (gate 2/4).
        run_hook_tests_on_bash_3_2
        ;;
    hooks-program)
        # The hook program's checks. The release gate runs it after `hooks-bash32` (gate 2/4).
        run_council_hooks_checks
        ;;
    integration)
        echo "Running integration tests..."
        uv run pytest tests/integration/ -v
        ;;
    contract)
        echo "Running contract tests..."
        uv run pytest tests/contract/ -v
        ;;
    ui-browser-quick|ui-browser-full)
        bash "$(dirname "$0")/internal/ui-browser-checks.sh" "$MODE"
        ;;
    e2e)
        # The only tests that talk to a RUNNING stack. Everything else in this
        # runner proves the code was right against fixtures the author wrote;
        # this proves an analysis started through the real API actually finishes,
        # and — since 2026-08-20 — that a workspace turn's question card can be
        # answered. That distinction is not academic: on 2026-08-18 every unit
        # and integration test was green while no analysis on the install could
        # complete, and on 2026-08-20 they were green again while an answered
        # question card did nothing at all. Both failures lived in the seam
        # between a real payload and a real workflow — the one place a fixture
        # cannot reach. The workspace leg carries its own VM
        # (scripts/internal/fake-agent/) and costs about 40 s.
        #
        # Needs the stack up:
        #   docker compose -f infrastructure/docker-compose.yml up -d
        # Point it at a small repository to keep the gate fast enough to run
        # before every deploy:
        #   SMOKE_REPO_PATH=/projects/<something-small> bash scripts/run-tests.sh e2e
        # Alert rules first: offline, seconds, and it fails the run before a
        # ten-minute analysis if the thing that is supposed to TELL us about a
        # stuck analysis cannot fire. A loaded rule is not a working rule.
        run_alert_rule_tests
        resolve_smoke_repo
        prepare_workspace_fixture
        prepare_review_lines_fixture
        prepare_fast_forward_fixture
        prepare_branch_writes_fixture
        prepare_commit_reads_fixture
        prepare_revision_writes_fixture
        prepare_defect_fix_fixture
        prepare_origin_line_fixture
        echo "Running e2e smoke against a live stack..."
        bash "$(dirname "$0")/internal/e2e-smoke.sh" "${SMOKE_BASE_URL:-http://localhost:8000}"
        ;;
    all)
        # ``all`` deliberately does NOT include e2e: it needs a live stack and is
        # measured in minutes, so it is its own mode rather than a surprise. It runs
        # serially: the integration tests start their containers once per session, and
        # under workers each worker would start its own Neo4j, Qdrant and Postgres.
        echo "Running all tests..."
        uv run pytest tests/ -v --cov=packages --cov=services --cov-report=term-missing
        run_diagram_validator_tests
        ;;
    *)
        echo "Usage: $0 {unit|alerts|hooks-bash32|hooks-program|integration|contract|all|e2e|ui-browser-quick|ui-browser-full}"
        exit 1
        ;;
esac
}; exit
