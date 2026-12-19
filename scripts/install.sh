#!/bin/sh
# install.sh — install AI Council from the images of one release, or update it. No checkout needed.
#
#   curl -fsSL https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh | sh
#
# Without arguments it installs the recommended release: the images the default registry holds under
# the moving tag `stable`. A second run of the same command updates in place — the install directory,
# its data and its settings stay. --tag pins one release (release-YYYY-MM-DD-HHMM), --registry names
# another registry, and both of them, once given, are recorded in DIR/infrastructure/.env, which is
# what a later run without them follows.
#
# It unpacks the release's installer set — the compose files, the configs they mount and the
# install engine — from the image REGISTRY/installer:TAG into DIR, then runs the engine there,
# DIR/scripts/quickstart.sh, which deploys the release's images. The set carries this script too, so
# the update is DIR/scripts/install.sh as well.
#
#   sh install.sh --verify     # name the release TAG stands for, and deploy nothing
#
# POSIX sh, not bash: it is read from a pipe by whatever `sh` the machine has. The engine it hands
# over to is bash.
#
# The engine also runs the host processes behind chat, workspace tasks and the knowledge review,
# built from what the deployed stack serves (scripts/lib/host-workers.sh), unless --no-host-workers
# declines them.
#
# What it does NOT do: remove a file an older release unpacked and a newer one no longer carries
# (the engine reads only what it names).
set -eu

say() { printf '[install] %s\n' "$*"; }
fail() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

# The release a person gets without naming one (OC-D34): the moving `stable` tag of this registry.
DEFAULT_REGISTRY="ghcr.io/ai-council-io/ai-council"
DEFAULT_TAG="stable"

usage() {
    cat <<HELP
Usage: install.sh [--registry REGISTRY] [--tag TAG] [--verify] [--dir DIR] [--no-pull] [quickstart options]

Installs AI Council from the images of one release, and updates it when run again. No argument is
needed: without them it installs the recommended release.

  --registry REGISTRY  where the release's images live     [$DEFAULT_REGISTRY]
                       a release already installed names its own in DIR/infrastructure/.env, and
                       that one is followed until --registry says otherwise
  --tag TAG            the release to install              [$DEFAULT_TAG]
                       --tag release-YYYY-MM-DD-HHMM pins that release instead
  --verify             name the release TAG stands for (the image's ai.council.release label) and
                       deploy nothing
  --dir DIR            where AI Council's files and settings live      [$DEFAULT_DIR]
  --no-pull            the images are already on this host (docker load)
  -h, --help           this text

Every other option goes to DIR/scripts/quickstart.sh (--tls-cert, --tls-key, --no-host-workers
to install without chat, workspace tasks and the knowledge review; see its --help),
and so do the answers for an unattended first run (AIC_ADMIN_EMAIL, AIC_PROJECTS_DIR,
AIC_UI_BASE_URL and, when that address is not localhost, AIC_PREVIEW_DOMAIN).
HELP
}

# Run from an unpacked set (DIR/scripts/install.sh), DIR is the set it lives in.
DEFAULT_DIR="$HOME/ai-council"
if [ -f "$0" ] && [ "$(basename "$0")" = install.sh ]; then
    here=$(cd "$(dirname "$0")" && pwd)
    if [ "$(basename "$here")" = scripts ] && [ -f "$here/quickstart.sh" ]; then
        DEFAULT_DIR=$(dirname "$here")
    fi
fi

REGISTRY=""
TAG=""
DIR=""
PULL=1
VERIFY=0
# What this script does not take goes to quickstart.sh: rebuilt in "$@" as the loop walks it.
count=$#
while [ "$count" -gt 0 ]; do
    arg=$1
    shift
    count=$((count - 1))
    case "$arg" in
        --registry|--tag|--dir)
            [ "$count" -gt 0 ] || fail "$arg needs a value"
            case "$arg" in
                --registry) REGISTRY=$1 ;;
                --tag) TAG=$1 ;;
                --dir) DIR=$1 ;;
            esac
            shift
            count=$((count - 1)) ;;
        --verify) VERIFY=1 ;;
        --no-pull) PULL=0; set -- "$@" "$arg" ;;
        -h|--help) usage; exit 0 ;;
        *) set -- "$@" "$arg" ;;
    esac
done
DIR=${DIR:-$DEFAULT_DIR}
case "$DIR" in /*) ;; *) DIR="$(pwd)/$DIR" ;; esac
[ ! -e "$DIR/.git" ] || fail "$DIR is a checkout of AI Council — install from it with scripts/quickstart.sh"

command -v docker >/dev/null 2>&1 || fail "docker not found — install Docker Engine with the compose plugin:
  https://docs.docker.com/engine/install/"
docker info >/dev/null 2>&1 || fail "the Docker daemon does not answer — start it, or add your user to the
docker group (sudo usermod -aG docker \$USER, then log in again)"

# An install names its registry and release in its .env: a later run follows them without a flag.
env_value() {
    [ -f "$DIR/infrastructure/.env" ] || return 0
    sed -n "s|^$1=||p" "$DIR/infrastructure/.env" | tail -1
}
[ -n "$REGISTRY" ] || REGISTRY=$(env_value AI_COUNCIL_IMAGE_REGISTRY)
[ -n "$REGISTRY" ] || REGISTRY=$DEFAULT_REGISTRY
[ -n "$TAG" ] || TAG=$(env_value AI_COUNCIL_IMAGE_TAG)
[ -n "$TAG" ] || TAG=$DEFAULT_TAG

IMAGE="$REGISTRY/installer:$TAG"
release_not_found() {
    if [ "$TAG" = "$DEFAULT_TAG" ]; then
        fail "the recommended release is not published: $IMAGE is not in the registry.
  Install a named one with --tag release-YYYY-MM-DD-HHMM, or name the registry that holds it with
  --registry."
    fi
    if [ "$PULL" -eq 1 ]; then
        fail "could not pull $IMAGE — check --registry and --tag"
    fi
    fail "$IMAGE is not on this host (--no-pull)"
}
if [ "$PULL" -eq 1 ]; then
    say "Pulling $IMAGE"
    docker pull "$IMAGE" >/dev/null || release_not_found
else
    docker image inspect "$IMAGE" >/dev/null 2>&1 || release_not_found
fi

# --verify answers "which release is this tag?" and stops: nothing is unpacked, no engine runs.
if [ "$VERIFY" -eq 1 ]; then
    # A label the image does not carry is an empty string, or `<no value>` from the template.
    release=$(docker image inspect --format '{{index .Config.Labels "ai.council.release"}}' "$IMAGE" 2>/dev/null || true)
    case "$release" in "" | "<no value>") release="" ;; esac
    say "tag $TAG in $REGISTRY"
    if [ -n "$release" ]; then
        say "release $release"
    else
        say "release name unknown — $IMAGE carries no ai.council.release label"
    fi
    installed=$(env_value AI_COUNCIL_IMAGE_TAG)
    if [ -n "$installed" ] && [ "$installed" != "$TAG" ]; then
        say "installed here: $installed"
    fi
    exit 0
fi

command -v bash >/dev/null 2>&1 || fail "bash not found — the install engine is a bash script"
command -v python3 >/dev/null 2>&1 || fail "python3 not found — the install engine needs it"

# The image has no program to run: a container is created, never started, and the set copied out of
# it — by the docker client, so the files belong to whoever runs this, not to root.
mkdir -p "$DIR"
container=$(docker create "$IMAGE" none) || fail "could not unpack $IMAGE"
if docker cp "$container:/ai-council/." "$DIR/"; then copied=1; else copied=0; fi
docker rm "$container" >/dev/null 2>&1 || true
[ "$copied" -eq 1 ] || fail "could not copy the installer set out of $IMAGE into $DIR"
say "Unpacked release $TAG into $DIR"

# Read from a pipe, the engine's first-run questions get the terminal, when there is one.
if [ ! -t 0 ] && (: </dev/tty) 2>/dev/null; then
    exec bash "$DIR/scripts/quickstart.sh" --registry "$REGISTRY" --tag "$TAG" "$@" </dev/tty
fi
exec bash "$DIR/scripts/quickstart.sh" --registry "$REGISTRY" --tag "$TAG" "$@"
