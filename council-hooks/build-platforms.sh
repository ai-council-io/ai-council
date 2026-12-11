#!/bin/sh
# Builds the hook program for every line of platforms.txt and lays the builds out as the
# hooks archive carries them:
#
#   <out>/ai-council-builds/platforms.txt
#   <out>/ai-council-builds/<name>/council-hooks        (council-hooks.exe on Windows)
#   <out>/ai-council-builds/THIRD-PARTY-LICENSES.txt    (the crates the builds link: third-party-licenses.sh)
#
# Run inside the build recipe (ui/Dockerfile, stage council-hooks-build), from the crate's
# directory. Every file gets mtime 0, so the archive that packs them has one digest per commit:
# that digest is the version self-update compares, and a build time in it would announce an
# update on every rebuild.
set -eu

out="${1:?usage: build-platforms.sh <out-dir>}"
dest="$out/ai-council-builds"
mkdir -p "$dest"
cp platforms.txt "$dest/platforms.txt"

grep -v '^[[:space:]]*#' platforms.txt | grep -v '^[[:space:]]*$' | while read -r name target _sysnames _machines; do
    cargo zigbuild --release --locked --target "$target"
    built="target/${target%.2.*}/release"
    mkdir -p "$dest/$name"
    if [ -f "$built/council-hooks.exe" ]; then
        cp "$built/council-hooks.exe" "$dest/$name/council-hooks.exe"
    else
        cp "$built/council-hooks" "$dest/$name/council-hooks"
    fi
    chmod 0755 "$dest/$name"/council-hooks*
done

sh third-party-licenses.sh "$dest/THIRD-PARTY-LICENSES.txt"

find "$out" -exec touch -h -d @0 {} +
