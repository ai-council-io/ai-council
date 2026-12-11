#!/usr/bin/env bash
# verify-builds.sh ARCHIVE — does a hooks archive (ai-council-hooks.tar.gz) carry a build of the
# hook program for every platform of the table build-platforms.sh built from? The table travels
# in the archive (ai-council-builds/platforms.txt), so the list checked is the recipe's own.
#
# Prints one line per platform, "present <name>" or "missing <name>", then one for the builds'
# third-party license notices, "notices-present <file>" or "notices-missing <file>". Exit 0 when
# all are there, 1 when some are missing, 2 when the archive cannot be read or its table names
# nothing.
#
# What it does not check: that a build runs. The installers ask the build of their own machine
# for `version`; the smoke leg 16p and the positive controls on macOS and Windows do the rest.
set -euo pipefail

archive="$1"
members="$(tar tzf "$archive" 2>/dev/null)" || exit 2
table="$(tar xzOf "$archive" ai-council-builds/platforms.txt 2>/dev/null)" || exit 2

missing=0
named=0
while read -r name target _; do
    case "$name" in '' | '#'*) continue ;; esac
    named=$((named + 1))
    build="ai-council-builds/$name/council-hooks"
    if [[ "$target" == *-windows-* ]]; then build+=".exe"; fi
    if [[ $'\n'"$members"$'\n' == *$'\n'"$build"$'\n'* ]]; then
        echo "present $name"
    else
        echo "missing $name"
        missing=1
    fi
done <<<"$table"
if ((named == 0)); then exit 2; fi
# The builds link third-party crates, whose third-party license notices travel with them
# (written by third-party-licenses.sh, OC-6.18).
notices="THIRD-PARTY-LICENSES.txt"
if [[ $'\n'"$members"$'\n' == *$'\n'"ai-council-builds/$notices"$'\n'* ]]; then
    echo "notices-present $notices"
else
    echo "notices-missing $notices"
    missing=1
fi
exit "$missing"
