#!/bin/sh
# Writes the third-party license notices of the hook program (OC-6.18): every crate the builds of
# platforms.txt link, as `cargo tree` resolves them from Cargo.lock, with the license and notice
# files the crate's source ships.
#
#   sh third-party-licenses.sh <out-file>      # from the crate's directory, after the builds
#
# build-platforms.sh runs it and puts the file beside the builds in the hooks archive
# (ai-council-builds/THIRD-PARTY-LICENSES.txt). The sources are read from cargo's registry, where
# the builds left them. A crate whose source is not there stops the script, so the file never
# leaves a crate out; it is written only when every crate was found.
#
# What it does not see: code a build takes from outside a crate (the Rust standard library, zig's C
# runtime on the cross targets). It lists the normal dependencies of every target, proc-macros
# included although they do not end up in the program: it errs on the side of naming more.
set -eu

out="${1:?usage: third-party-licenses.sh <out-file>}"
registry="${CARGO_HOME:-$HOME/.cargo}/registry/src"

set --
# shellcheck disable=SC2013  # words are wanted: the pipeline prints one target per line, nothing else
for target in $(grep -v '^[[:space:]]*#' platforms.txt | awk 'NF {print $2}' | sed 's/\.2\..*//'); do
    case "$target" in
        universal2-apple-darwin) set -- "$@" --target x86_64-apple-darwin --target aarch64-apple-darwin ;;
        *) set -- "$@" --target "$target" ;;
    esac
done

# Captured first: a failing cargo inside a pipeline would not stop a POSIX sh, which has no pipefail.
tree=$(cargo tree --locked -e normal --prefix none --format '{p}|{l}|{r}' "$@")
# One line per crate: a crate printed again is marked " (*)"; the program itself is a path crate.
crates=$(printf '%s\n' "$tree" | sed 's/ (\*)$//' | grep -v -e '^$' -e ' (/' | sort -u)

rule='=============================================================================='
partial=$(mktemp)
{
    echo 'Third-party software in the AI Council hook program'
    echo
    echo 'The council-hooks program links the following crates. Each is distributed under its own'
    echo 'license, reproduced below as the crate ships it.'
} > "$partial"

while IFS='|' read -r package license repository; do
    package=${package% (proc-macro)}
    name=${package% v*}
    version=${package##* v}
    source=''
    for dir in "$registry"/*/"$name-$version"; do
        if [ -d "$dir" ]; then source=$dir; break; fi
    done
    if [ -z "$source" ]; then
        echo "ERROR: the source of $name $version is not under $registry — run this after the build that fetched it" >&2
        exit 1
    fi
    where=${repository:-https://crates.io/crates/$name/$version}
    {
        printf '\n%s\n\n%s %s\n' "$rule" "$name" "$version"
        printf 'License: %s\n' "${license:-not declared in its Cargo.toml (see the files below)}"
        case "$license" in
            *MPL-* | *EPL-* | *LGPL-* | *CDDL-*) printf 'Source code: %s\n' "$where" ;;
        esac
        found=0
        for file in "$source"/*; do
            [ -f "$file" ] || continue
            case "${file##*/}" in
                [Ll][Ii][Cc][Ee][Nn][CcSs][Ee]* | [Cc][Oo][Pp][Yy][Ii][Nn][Gg]* | [Nn][Oo][Tt][Ii][Cc][Ee]* | UNLICENSE*) ;;
                *) continue ;;
            esac
            found=1
            printf '\n--- %s ---\n' "${file##*/}"
            cat "$file"
        done
        if [ "$found" = 0 ]; then
            printf 'The crate ships no license file; its full text and notices are in its source: %s\n' "$where"
        fi
    } >> "$partial"
done <<EOF
$crates
EOF

# mktemp makes the file private (0600); the archive hands it to whoever installs.
chmod 0644 "$partial"
mv "$partial" "$out"
