#!/usr/bin/env bash
# The agent runtime's recipe: the steps that lay out the tree the Council agent runs from
# (normally /opt/ai-council) — uv, a standalone Python, Claude Code, jq, Node, the agent's
# vendor tools (Playwright MCP, codex, gemini), the chromium Playwright MCP drives, and the
# launchers everything calls them through.
#
# One recipe for both ways the tree is built: the host-runtime archive build runs these steps
# in its image, and a developer VM whose Council serves no archive runs them itself. What is
# fetched is pinned in pins.sh and tools/package-lock.json, beside this file.
#
# What it does NOT do: the agent's own Python packages (the caller syncs them into
# <root>/venv), the system libraries chromium links (the archive bundles its own, a VM takes
# its distribution's), and anything that must run as another user. It needs a network to every
# address it names; a refused or failed download stops it and names the address.
#
# Usage: recipe.sh <root> <step>...        run the steps, in the order given, into <root>
#        recipe.sh --steps                 print every step, in the order a whole build runs them
#        recipe.sh --host-tools <step>...  print `<program> <Debian package>` for every program of
#                                          the machine those steps run, once each
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STEPS=(uv python claude jq node tools chromium launchers seal)

# The machine's own programs each step runs, beyond bash and coreutils, and the Debian/Ubuntu
# package that carries each. A run checks them all before its first download.
declare -A STEP_TOOLS=([uv]="curl tar gzip" [python]="" [claude]="curl" [jq]="curl" [node]="curl tar xz" [tools]="" [chromium]="" [launchers]="" [seal]="")
declare -A PACKAGE_OF=([curl]=curl [tar]=tar [gzip]=gzip [xz]=xz-utils)

die() { echo "agent-runtime recipe: $*" >&2; exit 1; }

# download <url> <dest> — the one place the recipe reaches the network.
download() {
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 --connect-timeout 30 --max-time 900 \
        -o "$2" "$1" || die "could not download $1"
}

# fetch <url> <sha256> <dest> — a pinned download: <dest> appears only when the bytes match.
fetch() {
    local url="$1" want="$2" dest="$3" got
    download "$url" "$dest.part"
    read -r got _ < <(sha256sum -- "$dest.part")
    if [[ "$got" != "$want" ]]; then
        rm -f -- "$dest.part"
        die "$url has sha256 $got, the pin in pins.sh is $want"
    fi
    mv -- "$dest.part" "$dest"
}

need() { [[ -x "$1" ]] || die "step $2 needs $1 — run step $3 first"; }

# host_tools <step>... — `<program> <package>` for each program the steps run, once each.
host_tools() {
    local step tool
    local -A seen=()
    for step in "$@"; do
        for tool in ${STEP_TOOLS[$step]}; do
            [[ -n "${seen[$tool]:-}" ]] && continue
            seen[$tool]=1
            printf '%s %s\n' "$tool" "${PACKAGE_OF[$tool]}"
        done
    done
}

# require_host_tools <step>... — stops, naming the step, the program and its package.
require_host_tools() {
    local step tool
    for step in "$@"; do
        for tool in ${STEP_TOOLS[$step]}; do
            command -v "$tool" >/dev/null 2>&1 \
                || die "step $step needs $tool on this machine (Debian/Ubuntu package ${PACKAGE_OF[$tool]})"
        done
    done
}

step_uv() {
    local asset="uv-x86_64-unknown-linux-musl"
    fetch "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${asset}.tar.gz" \
        "$UV_SHA256" "$WORK/uv.tar.gz"
    tar -xzf "$WORK/uv.tar.gz" -C "$WORK"
    install -D -m 0755 "$WORK/$asset/uv" "$ROOT/bin/uv"
    "$ROOT/bin/uv" --version
}

# The interpreter lives under <root>/python, so the venv's links into it survive the tree being
# packed and unpacked at the same path. Its own site-packages arrives with pip, setuptools,
# pkg_resources and _distutils_hack: nothing can import them (a uv venv does not put the base
# site-packages on sys.path, nothing here runs pip), yet they ship, and setuptools vendors code a
# scanner reports (CVE-2026-23949, CVE-2026-24049, measured 2026-09-07). They are deleted, not
# upgraded, and the directory is then required to be empty, so a new base that bundles
# something else stops the build instead of shipping it.
step_python() {
    need "$ROOT/bin/uv" python uv
    UV_PYTHON_INSTALL_DIR="$ROOT/python" UV_PYTHON_BIN_DIR="$WORK/python-bin" \
        "$ROOT/bin/uv" python install "$PYTHON_VERSION"
    local found sp interpreter
    found=("$ROOT"/python/cpython-*/lib/python"$PYTHON_VERSION"/site-packages)
    [[ ${#found[@]} -eq 1 && -d "${found[0]}" ]] \
        || die "expected one interpreter under $ROOT/python, found: ${found[*]}"
    sp="${found[0]}"
    interpreter="${sp%/lib/python*}/bin/python3"
    rm -rf "$sp"/pip "$sp"/pip-*.dist-info "$sp"/setuptools "$sp"/setuptools-*.dist-info \
        "$sp"/pkg_resources "$sp"/_distutils_hack "$sp"/distutils-precedence.pth
    local left=()
    for entry in "$sp"/* "$sp"/.[!.]*; do
        [[ -e "$entry" && "${entry##*/}" != README.txt ]] && left+=("${entry##*/}")
    done
    [[ ${#left[@]} -eq 0 ]] || die "the base interpreter still ships: ${left[*]}"
    "$interpreter" -c "import sys; print(sys.version)"
}

# Claude Code's installer puts the binary under $HOME; it runs with a scratch HOME so that the
# home of whoever runs the recipe (root on a VM) keeps its own Claude Code untouched.
# CLAUDE_INSTALL_ALLOW_SUDO is set on purpose: the Enrol VM one-liner runs everything under sudo,
# and the installer refuses SUDO_USER lest the binary land in root's home — with a scratch HOME it
# lands in neither.
step_claude() {
    local version="${CLAUDE_CODE_VERSION:-$CLAUDE_CODE_DEFAULT_VERSION}" home="$WORK/claude-home"
    mkdir -p "$home"
    download "https://claude.ai/install.sh" "$WORK/claude-install.sh"
    HOME="$home" CLAUDE_INSTALL_ALLOW_SUDO=1 bash "$WORK/claude-install.sh" "$version"
    [[ -e "$home/.local/bin/claude" ]] || die "the Claude Code installer left no $home/.local/bin/claude"
    install -D -m 0755 "$(readlink -f "$home/.local/bin/claude")" "$ROOT/bin/claude"
    "$ROOT/bin/claude" --version > "$ROOT/claude-version.txt"
    cat "$ROOT/claude-version.txt"
}

# The convention hooks parse their configuration and every answer of Council with jq.
step_jq() {
    fetch "https://github.com/jqlang/jq/releases/download/jq-${JQ_VERSION}/jq-linux-amd64" \
        "$JQ_SHA256" "$WORK/jq"
    install -D -m 0755 "$WORK/jq" "$ROOT/bin/jq"
    "$ROOT/bin/jq" --version
}

step_node() {
    fetch "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
        "$NODE_SHA256" "$WORK/node.tar.xz"
    mkdir -p "$ROOT/node"
    tar -xJf "$WORK/node.tar.xz" -C "$ROOT/node" --strip-components=1
    "$ROOT/node/bin/node" --version
}

# Exactly what the lock names; npm's cache stays in the scratch directory.
step_tools() {
    need "$ROOT/node/bin/npm" tools node
    install -D -m 0644 "$HERE/tools/package.json" "$ROOT/tools/package.json"
    install -D -m 0644 "$HERE/tools/package-lock.json" "$ROOT/tools/package-lock.json"
    (cd "$ROOT/tools" && PATH="$ROOT/node/bin:$PATH" npm_config_cache="$WORK/npm-cache" \
        npm ci --omit=dev --no-audit --no-fund)
}

# chromium of the revision THIS @playwright/mcp expects, through its own installer (a separately
# pinned playwright downloads a revision the server cannot find). The headless shell it also
# downloads is never started — the agent launches full chromium — so it is removed (262 MB).
step_chromium() {
    need "$ROOT/tools/node_modules/.bin/playwright-mcp" chromium tools
    PATH="$ROOT/node/bin:$PATH" PLAYWRIGHT_BROWSERS_PATH="$ROOT/ms-playwright" \
        "$ROOT/tools/node_modules/.bin/playwright-mcp" install-browser chromium
    rm -rf "$ROOT"/ms-playwright/chromium_headless_shell-*
}

step_launchers() {
    mkdir -p "$ROOT/bin"
    sh "$HERE/write_launchers.sh" "$ROOT"
}

# Nothing that fetches packages stays: npm, npx and corepack reach the registry, and without them
# a stray call fails at once instead of hanging on a network the host may not have.
step_seal() {
    rm -rf "$ROOT/node/bin/npm" "$ROOT/node/bin/npx" "$ROOT/node/bin/corepack" \
        "$ROOT/node/lib/node_modules/npm" "$ROOT/node/lib/node_modules/corepack"
    local dir
    for dir in node tools ms-playwright browser-libs; do
        [[ -d "$ROOT/$dir" ]] && chmod -R a+rX "$ROOT/$dir"
    done
    return 0
}

check_steps() {
    local step s known
    for step in "$@"; do
        known=0
        for s in "${STEPS[@]}"; do [[ "$s" == "$step" ]] && known=1; done
        [[ $known -eq 1 ]] || die "unknown step '$step' (steps: ${STEPS[*]})"
    done
}

main() {
    if [[ "${1:-}" == --steps ]]; then
        printf '%s\n' "${STEPS[@]}"
        return 0
    fi
    if [[ "${1:-}" == --host-tools ]]; then
        shift
        check_steps "$@"
        host_tools "$@"
        return 0
    fi
    [[ $# -ge 2 ]] || die "usage: recipe.sh <root> <step>... (steps: ${STEPS[*]})"
    ROOT="$1"
    shift
    # The launchers and the venv record absolute paths into this tree.
    [[ "$ROOT" == /* ]] || die "the root must be an absolute path, got '$ROOT'"
    local step
    check_steps "$@"
    require_host_tools "$@"
    # shellcheck source=pins.sh
    source "${AGENT_RUNTIME_PINS:-$HERE/pins.sh}"
    mkdir -p "$ROOT"
    WORK="$(mktemp -d)"
    trap 'rm -rf -- "$WORK"' EXIT
    for step in "$@"; do
        echo "agent-runtime recipe: step $step"
        "step_$step"
    done
}

main "$@"
