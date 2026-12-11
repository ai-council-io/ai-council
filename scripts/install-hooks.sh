#!/bin/sh
# Install AI Council into the agents on this machine — the loader for Linux and macOS (HK-D16);
# Windows has its own, install-hooks.ps1. It gets this machine's build of the hook program ready and
# runs `council-hooks install`, which does everything else: asks the Council about the key, finds
# the agents, puts itself in place, writes Council's tree and every agent's settings, and reports.
# Idempotent — safe to run again.
#
# POSIX sh, on purpose: it runs where there is no bash (Alpine's busybox ash; HK-D8), and bash, dash
# and busybox ash all run it (tests/unit/test_hooks/test_the_installer_puts_the_program_in_place.py).
# Programs already installed fetch /install-hooks.sh and run it with bash, so bash must keep working.
#
# Two modes, auto-detected:
#   link     — run from a repo checkout (``sh scripts/install-hooks.sh``): the program is built from
#              the checkout with cargo, and the hook package is a link into it.
#   download — run via ``sh -c "$(curl …)"`` with no checkout (a remote dev machine): the hooks
#              archive is downloaded from a Council and this machine's build is taken from it.
#              Requires AI_COUNCIL_URL; AI_COUNCIL_API_TOKEN authenticates the hooks and MCP. This
#              is the command the UI hands out at Profile → API Keys.
# `--uninstall` takes Council out with the program already on the machine; nothing is downloaded.
set -eu

HOOKS_DIR="${HOME}/.claude/hooks"

# What this run does: put Council in place (no argument), or take it out of every agent this
# installer has a target for (--uninstall, HK-7.2). Anything else is refused before a write.
ACTION="install"
case "${1:-}" in
  "") ;;
  --uninstall) ACTION="uninstall" ;;
  *)
    echo "usage: install-hooks.sh [--uninstall]" >&2
    exit 2
    ;;
esac

# Link mode only when this file is a checkout's scripts/install-hooks.sh: under ``sh -c "$(curl …)"``
# $0 is the shell, and a copy saved elsewhere has no hook package beside it.
SCRIPT_DIR=""
case "$0" in
  install-hooks.sh | */install-hooks.sh)
    SCRIPT_DIR="$(cd "$(dirname -- "$0")" 2>/dev/null && pwd || true)"
    ;;
esac

if [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR/hooks/ai-council-conventions" ]; then
  MODE="link"
  PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
else
  MODE="download"
  DOWNLOAD_BASE="${AI_COUNCIL_URL:-}"
  if [ -z "$DOWNLOAD_BASE" ] && [ "$ACTION" = "install" ]; then
    echo "ERROR: remote install requires AI_COUNCIL_URL (the Council base URL)." >&2
    echo "       Example:" >&2
    echo "         AI_COUNCIL_API_TOKEN=aic_... AI_COUNCIL_URL=https://council.example.com \\" >&2
    echo "           sh -c \"\$(curl -fsSL https://council.example.com/install-hooks.sh || echo exit 22)\"" >&2
    exit 1
  fi
  DOWNLOAD_BASE="${DOWNLOAD_BASE%/}"
fi

# ---------------------------------------------------------------------------
# Preflight: what the loader itself runs. The program needs nothing else on the machine.
# ---------------------------------------------------------------------------
_have() { command -v "$1" >/dev/null 2>&1; }

if [ "$MODE" = "download" ] && [ "$ACTION" = "install" ]; then
  for _t in curl tar; do
    _have "$_t" || { echo "ERROR: '$_t' is required for a remote install." >&2; exit 1; }
  done
fi

# ---------------------------------------------------------------------------
# The hook program (council-hooks/, HK-2): the build for this machine
# ---------------------------------------------------------------------------
# The archive carries a build per platform and the table they were built from
# (ai-council-builds/platforms.txt, council-hooks/platforms.txt in the tree). Of the lines whose
# `uname -s` globs and `uname -m` globs both match, in the table's order, the build run is the first
# that answers `version` — on Linux the glibc build, else the static musl one (Alpine, NixOS without
# nix-ld; HK-D8). That build puts itself in place (`council-hooks install`). A machine none of them
# serves is REFUSED in words, a reason per build, before anything of Council is written — there is
# no partial install (HK-D8, HK-3.5); a program an earlier install left stays as it was.
PROGRAM_DIR="$HOOKS_DIR/ai-council-bin"
PROGRAM_STATE=""

# _matches_any GLOBS VALUE — GLOBS is a comma list of shell patterns. `set -f`: a `*` in the table
# must stay a pattern, not become the names of the files in the current directory.
_matches_any() {
  _ma_globs="$1"
  _ma_value="$2"
  _ma_saved_ifs="$IFS"
  _ma_found=1
  IFS=,
  set -f
  for _ma_glob in $_ma_globs; do
    case "$_ma_value" in $_ma_glob) _ma_found=0; break ;; esac
  done
  set +f
  IFS="$_ma_saved_ifs"
  return "$_ma_found"
}

# platforms_of TABLE SYSNAME MACHINE — prints the platforms the table names for them, one a line,
# in its order; fails when it names none.
platforms_of() {
  _po_found=1
  while read -r _po_name _po_target _po_sysnames _po_machines; do
    case "$_po_name" in '' | '#'*) continue ;; esac
    if _matches_any "$_po_sysnames" "$2" && _matches_any "$_po_machines" "$3"; then
      printf '%s\n' "$_po_name"
      _po_found=0
    fi
  done < "$1"
  return "$_po_found"
}

# _why_no_answer PLATFORM RC ANSWER — the reason a build's `version` gave, in the words a person reads.
_why_no_answer() {
  if [ "$2" -eq 126 ] || [ "$2" -eq 127 ]; then
    printf 'the %s build does not start here (exit %s): %s' "$1" "$2" "$3"
  else
    printf "the %s build failed to answer 'version' (exit %s): %s" "$1" "$2" "$3"
  fi
}

# _no_start_hints — told beside a build that did not start (126/127): what that usually means.
_no_start_hints() {
  echo "       The Linux glibc builds need glibc 2.17 or newer, the musl builds need nothing; NixOS runs the" >&2
  echo "       glibc ones only with nix-ld. Exit 126 is also a directory mounted noexec: set TMPDIR to one that is not." >&2
}

# _program_unavailable WHY [LINE] — no program for this machine: say why, in the person's words.
# The install is then refused (refuse_without_program); nothing is removed.
_program_unavailable() {
  PROGRAM_STATE="unavailable: $1"
  echo "ERROR: the AI Council hook program cannot run on this machine: $1" >&2
  if [ -n "${2:-}" ]; then echo "       $2" >&2; fi
}

# refuse_without_program — HK-D8: every hook runs on the program, so a machine it cannot serve
# gets no install at all, and is told so; what an earlier install left is not touched.
refuse_without_program() {
  case "$PROGRAM_STATE" in unavailable*) ;; *) return 0 ;; esac
  echo "       Nothing was installed or changed: every Council hook runs on this program (HK-D8)." >&2
  _cleanup
  exit 1
}

# _build_in DIR — the build a platform's directory carries, "" when it carries none.
_build_in() {
  for _bi_build in "$1"/council-hooks*; do
    if [ -f "$_bi_build" ]; then printf '%s\n' "$_bi_build"; return 0; fi
  done
  return 0
}

# stage_program_from_builds DIR — the download road: pick this machine's build from the builds the
# archive carried. It runs the install below, which puts it in place.
stage_program_from_builds() {
  _sb_builds="$1"
  _sb_sysname="$(uname -s 2>/dev/null || echo unknown)"
  _sb_machine="$(uname -m 2>/dev/null || echo unknown)"
  if [ ! -f "$_sb_builds/platforms.txt" ]; then
    _program_unavailable "this Council's hooks archive carries no build of it (an older Council)"
    return 0
  fi
  if ! _sb_tried="$(platforms_of "$_sb_builds/platforms.txt" "$_sb_sysname" "$_sb_machine")"; then
    _program_unavailable "there is no build for this platform ($_sb_sysname $_sb_machine)" \
      "Builds exist for: $(awk '!/^[[:space:]]*#/ && NF {printf "%s%s", sep, $1; sep = " "} END {print ""}' "$_sb_builds/platforms.txt")."
    return 0
  fi
  _stage_first_answering "$_sb_builds" "$_sb_tried"
}

# _stage_first_answering BUILDS PLATFORMS — stage the first of PLATFORMS (one a line) whose build
# answers `version`; when none does, tell why for each.
_stage_first_answering() {
  _sf_reasons=""
  _sf_no_start=0
  while read -r _sf_platform; do
    _sf_build="$(_build_in "$1/$_sf_platform")"
    if [ -z "$_sf_build" ]; then
      _sf_reasons="${_sf_reasons:+$_sf_reasons; }the archive names $_sf_platform and carries no build of it"
      continue
    fi
    _sf_rc=0
    _sf_answer="$("$_sf_build" version 2>&1 </dev/null)" || _sf_rc=$?
    if [ "$_sf_rc" -eq 0 ]; then
      [ -z "$_sf_reasons" ] || echo "[..] $_sf_reasons — the $_sf_platform build answers, installing it"
      STAGED_BUILD="$_sf_build"
      STAGED_PLATFORM="$_sf_platform"
      return 0
    fi
    if [ "$_sf_rc" -eq 126 ] || [ "$_sf_rc" -eq 127 ]; then _sf_no_start=1; fi
    _sf_reasons="${_sf_reasons:+$_sf_reasons; }$(_why_no_answer "$_sf_platform" "$_sf_rc" "$_sf_answer")"
  done <<EOF
$2
EOF
  _program_unavailable "$_sf_reasons"
  if [ "$_sf_no_start" -eq 1 ]; then _no_start_hints; fi
}

# stage_program_from_checkout — the link road: build this checkout's program with cargo, inside the
# checkout. It runs the install below, which puts it in place.
stage_program_from_checkout() {
  _sc_crate="$PROJECT_ROOT/council-hooks"
  if ! _have cargo; then
    _program_unavailable "cargo is not installed, and link mode builds the program from this checkout" \
      "Install Rust with rustup (https://rustup.rs) and run this installer again."
    return 0
  fi
  _sc_jobs=$(( $(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 2) / 2 ))
  [ "$_sc_jobs" -ge 1 ] || _sc_jobs=1
  echo "[..] Building the hook program from $_sc_crate (cargo; the first build takes a minute)"
  if ! (cd "$_sc_crate" && CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-$_sc_jobs}" cargo build --release --locked --quiet); then
    _program_unavailable "cargo could not build $_sc_crate (its output is above)"
    return 0
  fi
  for _sc_built in "$_sc_crate/target/release/council-hooks.exe" "$_sc_crate/target/release/council-hooks"; do
    [ -f "$_sc_built" ] && break
  done
  STAGED_BUILD="$_sc_built"
  STAGED_PLATFORM="$(uname -s)-$(uname -m) (built from the checkout)"
}

STAGED_BUILD=""
STAGED_PLATFORM=""
STAGE_DIR=""
TMP_TAR=""

_cleanup() {
  if [ -n "$STAGE_DIR" ]; then rm -rf "$STAGE_DIR"; fi
  if [ -n "$TMP_TAR" ]; then rm -f "$TMP_TAR"; fi
}

# The program, made runnable before anything is written to the machine, so that it can look for the
# agents while nothing of Council is on disk (HK-7.2): link mode builds it with cargo inside the
# checkout, download mode downloads the archive and unpacks its builds into a scratch directory.
council_stage_program() {
  if [ "$MODE" = "link" ]; then
    stage_program_from_checkout
    return 0
  fi
  _cs_url="${DOWNLOAD_BASE}/agent/ai-council-hooks.tar.gz"
  TMP_TAR="$(mktemp)"
  echo "[..] Downloading hooks from ${_cs_url}"
  if ! curl -fsSL --max-time 60 -o "$TMP_TAR" "$_cs_url"; then
    rm -f "$TMP_TAR"
    echo "ERROR: failed to download ${_cs_url}" >&2
    echo "       Check that AI_COUNCIL_URL points at a reachable Council serving /agent/." >&2
    exit 1
  fi
  STAGE_DIR="$(mktemp -d)"
  tar xzf "$TMP_TAR" -C "$STAGE_DIR" ai-council-builds 2>/dev/null || true
  stage_program_from_builds "$STAGE_DIR/ai-council-builds"
}

# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
if [ "$ACTION" = "uninstall" ]; then
  _program=""
  for _candidate in "$PROGRAM_DIR/council-hooks" "$PROGRAM_DIR/council-hooks.exe"; do
    if [ -x "$_candidate" ]; then _program="$_candidate"; break; fi
  done
  if [ -z "$_program" ]; then
    _left=""
    for _entry in "$HOOKS_DIR"/ai-council-* "$HOOKS_DIR"/.ai-council-*; do
      [ -e "$_entry" ] || [ -L "$_entry" ] || continue
      _left="${_left}         $_entry
"
    done
    if [ -z "$_left" ]; then
      echo "[ok] Nothing of AI Council is on this machine: no hook program in $PROGRAM_DIR, no tree in $HOOKS_DIR."
      exit 0
    fi
    echo "ERROR: the hook program is gone from $PROGRAM_DIR, and it is what takes Council out of the" >&2
    echo "       agents' settings. Run this installer once without --uninstall, then again with it." >&2
    printf '       Council left in %s:\n%s' "$HOOKS_DIR" "$_left" >&2
    exit 1
  fi
  if [ "$MODE" = "link" ]; then set -- --link "$SCRIPT_DIR"; else set --; fi
  AI_COUNCIL_HOOKS_ROOT="$HOOKS_DIR" "$_program" install --uninstall "$@"
  exit $?
fi

council_stage_program
if [ -z "$STAGED_BUILD" ] && [ -z "$PROGRAM_STATE" ]; then
  _program_unavailable "no build of it was prepared for this machine"
fi
refuse_without_program

if [ "$MODE" = "download" ]; then
  set -- --archive "$TMP_TAR" --from "$DOWNLOAD_BASE"
else
  set -- --link "$SCRIPT_DIR"
fi
set +e
AI_COUNCIL_HOOKS_ROOT="$HOOKS_DIR" "$STAGED_BUILD" install "$@" --program "$STAGED_PLATFORM"
_rc=$?
set -e
_cleanup
exit "$_rc"
