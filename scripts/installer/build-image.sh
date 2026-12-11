#!/usr/bin/env bash
# build-image.sh IMAGE [--release NAME] — build this checkout's installer image under the name
# IMAGE, which a release gives as <registry>/installer:<tag>, beside its other images.
# scripts/install.sh unpacks it on a machine that has no checkout.
#
# --release NAME puts the label ai.council.release=NAME on the image, so `scripts/install.sh
# --verify` can name the release a moving tag such as `stable` stands for. A checkout that does
# not know its release name builds the image without it.
#
# The build context is the installer set itself, streamed as a tar (installer_set.py --context -):
# nothing of the checkout beyond the set reaches the image, and no directory is staged.
set -euo pipefail

usage() { echo "usage: scripts/installer/build-image.sh IMAGE [--release NAME]" >&2; exit 2; }

image=""
release=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --release)
            [[ $# -ge 2 && -n "$2" ]] || usage
            release=$2
            shift 2 ;;
        -*) usage ;;
        *)
            [[ -z "$image" ]] || usage
            image=$1
            shift ;;
    esac
done
[[ -n "$image" ]] || usage

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
build=(docker build --quiet --tag "$image")
[[ -z "$release" ]] || build+=(--label "ai.council.release=$release")
# no-security-refresh: the image is FROM scratch and holds only files of the set — no package manager, no packages to upgrade.
python3 "$here/installer_set.py" --root "$root" --context - | "${build[@]}" -
