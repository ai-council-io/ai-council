# shellcheck shell=bash
# Release image retention — ONE definition for every host that holds release images:
# the build host (the release build), a git-checkout deployment (scripts/deploy-stack.sh)
# and an offline bundle installation (its upgrade; the bundle ships this file as
# lib/release-images.sh).
#
# WHAT THIS DOES NOT DO
# * It never touches a registry. Only LOCAL tags are removed; a pushed release is the
#   way back, and `docker pull` restores any tag removed here.
# * It never removes an image a container still holds: `docker rmi` runs without `-f`,
#   and the daemon refuses an image in use. The refusal is counted and reported.
# * It does not know which release is RUNNING or which one is the way back; the caller
#   names the releases to keep. A caller that cannot name one removes nothing.
# * It measures free space on the filesystems that hold image layers (Docker's root dir
#   and the containerd snapshotter root), not on the volumes the databases write to —
#   on a single-disk host they are the same disk, elsewhere they are not.
#
# WHY IT EXISTS
# 2026-10-06, production: the root disk filled and Neo4j stopped with "critical error,
# needs to be restarted". Eight releases' worth of images stood on the host — every deploy
# pulled a full new set (3–9 GiB unique) and nothing on a deploy host ever removed one:
# the only retention lived in the release build, which runs on the build host. Knowledge:
# knowledge/note/67d0119eb6a744f4b607b09ca836df30.
#
# Contract with the caller:
#   * the caller defines `log` and `warn`;
#   * nothing here calls `exit`, and every step works with `set -e` on or off: a step
#     returns a code the caller reads with `$?` after a plain call.
#   * deciding WHAT to remove happens in this process, never on a pipeline's exit status
#     (see the MUST rule on pipelines gating destructive actions).

# The shape the release build gives a release name:
#
#     release-<YYYY-MM-DD>-<HHMM>[-<cpu baseline>][-<collision counter>]
#
# The suffix is deliberately open (`-.+`) rather than an alternation of the baselines
# `_cpu_level_rank` accepts. Enumerating them would put a second copy of that list here,
# and the one who forgets to update it gets no error — only a disk that grows. Everything
# after the timestamp is a release tag by construction, so matching it generically costs
# nothing: the anchor plus the fixed-width date-and-time is what keeps `latest`,
# `bge-small-en-v1.5`, `models-2` and `1.29.7-cve1` out.
#
# It is also the safe direction to be wrong in. Over-matching removes a LOCAL tag that a
# `docker pull` brings back; under-matching is invisible, because a tag this pattern
# cannot see is never removed and the prune reports "Nothing to prune". Measured
# 2026-09-21: `--cpu-baseline` appended `-x86-64-v2` to the name, the pattern was never
# widened, and eight release image sets stood on a host whose RELEASE_KEEP_LOCAL is 3.
RELEASE_TAG_REGEX='^release-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{4}(-.+)?$'

# Filesystems that hold image layers besides Docker's own root dir. With the containerd
# image store (the default on recent Docker) the layers live here — measured on
# production 2026-10-06: /var/lib/containerd held 13.9 GiB of the image bytes.
RELEASE_IMAGES_EXTRA_ROOTS="${RELEASE_IMAGES_EXTRA_ROOTS-/var/lib/containerd}"

# _release_images_in_prefixes <repository> <prefix>... — 0 when the repository starts
# with one of the prefixes. A plain prefix match: a repository named by no prefix is
# someone else's.
_release_images_in_prefixes() {
    local repo="$1" prefix
    shift
    for prefix in "$@"; do
        [[ -n "$prefix" && "$repo" == "$prefix"* ]] && return 0
    done
    return 1
}

# _release_images_gib <KiB> — "12.3", for messages.
_release_images_gib() {
    awk -v k="$1" 'BEGIN { printf "%.1f", k / 1048576 }'
}

# release_images_release_tags < image references — every distinct release tag, sorted.
# `repo@sha256:…`, an untagged `host:port/repo` and non-release tags yield nothing.
release_images_release_tags() {
    local ref tag
    local -A seen=()
    while IFS= read -r ref; do
        ref="${ref//[[:space:]]/}"
        [[ "$ref" == *:* ]] || continue
        tag="${ref##*:}"
        [[ "$tag" != */* ]] || continue
        [[ "$tag" =~ $RELEASE_TAG_REGEX ]] || continue
        seen["$tag"]=1
    done
    (( ${#seen[@]} > 0 )) || return 0
    printf '%s\n' "${!seen[@]}" | sort
}

# release_images_single < release tags — the tag when exactly one arrives, nothing when
# none or several do: a compose set that names two releases names no release.
release_images_single() {
    local tag
    local -a tags=()
    while IFS= read -r tag; do
        if [[ -n "$tag" ]]; then
            tags+=("$tag")
        fi
    done
    if (( ${#tags[@]} == 1 )); then
        printf '%s\n' "${tags[0]}"
    fi
    return 0
}

# release_images_repo_prefixes < image references — the repository prefix (everything up
# to the image name, with its trailing slash) of every release-tagged reference, distinct.
# On a git-checkout deployment that is the registry path the release was pushed under;
# in a bundle it is `ai-council-dist/`.
release_images_repo_prefixes() {
    local ref tag repo
    local -A seen=()
    while IFS= read -r ref; do
        ref="${ref//[[:space:]]/}"
        [[ "$ref" == *:* ]] || continue
        tag="${ref##*:}"
        [[ "$tag" != */* && "$tag" =~ $RELEASE_TAG_REGEX ]] || continue
        repo="${ref%:*}"
        [[ "$repo" == */* ]] || continue
        seen["${repo%/*}/"]=1
    done
    (( ${#seen[@]} > 0 )) || return 0
    printf '%s\n' "${!seen[@]}" | sort
}

# release_images_prune <keep tags> <repository prefix>...
#
# Removes every local image tag that is release-shaped, lives under one of the prefixes,
# and is not in the keep set (tags separated by spaces or newlines). Returns 0 when it
# decided — removals that the daemon refused because a container holds the image are
# reported, not failed — and 1 when it could not decide: no tag to keep, no repository,
# or no image listing. In every case where it cannot decide, it removes nothing.
release_images_prune() {
    local keep="$1"
    shift
    local -A keep_set=()
    local tag
    for tag in $keep; do
        keep_set["$tag"]=1
    done
    if (( ${#keep_set[@]} == 0 )); then
        warn "image retention: no release to keep was named — nothing removed"
        return 1
    fi
    if (( $# == 0 )); then
        warn "image retention: no image repository was named — nothing removed"
        return 1
    fi

    local listing
    if ! listing="$(docker images --format '{{.Tag}}\t{{.Repository}}:{{.Tag}}' 2>/dev/null)"; then
        warn "image retention: could not list local images — nothing removed"
        return 1
    fi

    local ref
    local -a stale=()
    while IFS=$'\t' read -r tag ref; do
        [[ -n "$ref" ]] || continue
        [[ "$tag" =~ $RELEASE_TAG_REGEX ]] || continue
        [[ -z "${keep_set[$tag]:-}" ]] || continue
        _release_images_in_prefixes "${ref%:*}" "$@" || continue
        stale+=("$ref")
    done <<<"$listing"

    if (( ${#stale[@]} == 0 )); then
        log "Nothing to prune"
        return 0
    fi
    log "Removing ${#stale[@]} image tag(s) of releases other than: ${!keep_set[*]}"
    # Per image, so one image a container still holds does not save all the others.
    local held=0
    for ref in "${stale[@]}"; do
        docker rmi "$ref" >/dev/null 2>&1 || held=$((held + 1))
    done
    (( held == 0 )) || warn "$held image(s) are still in use and were kept"
    return 0
}

# release_images_previous <current tag> <tag that ran before this deploy> <prefix>...
#
# The way back after this deploy: what ran before it, when that is known and is not the
# release being deployed. Otherwise — the same release deployed again, or nothing could
# say what was running — the newest OTHER release tag present under the prefixes, by name
# (the name begins with its cut time). Prints nothing when there is none.
release_images_previous() {
    local current="$1" running="$2"
    shift 2
    if [[ -n "$running" && "$running" != "$current" ]]; then
        printf '%s\n' "$running"
        return 0
    fi
    local listing
    listing="$(docker images --format '{{.Tag}}\t{{.Repository}}:{{.Tag}}' 2>/dev/null)" || return 0
    local tag ref best=""
    while IFS=$'\t' read -r tag ref; do
        [[ -n "$ref" && "$tag" != "$current" ]] || continue
        [[ "$tag" =~ $RELEASE_TAG_REGEX ]] || continue
        _release_images_in_prefixes "${ref%:*}" "$@" || continue
        if [[ "$tag" > "$best" ]]; then
            best="$tag"
        fi
    done <<<"$listing"
    if [[ -n "$best" ]]; then
        printf '%s\n' "$best"
    fi
    return 0
}

# release_images_free_kib — the smallest available KiB among the filesystems that hold
# image layers. Returns 1, printing nothing, when none could be measured.
release_images_free_kib() {
    local -a roots=()
    local root dir avail min=""
    root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" || root=""
    if [[ -n "$root" ]]; then
        roots+=("$root")
    fi
    for dir in $RELEASE_IMAGES_EXTRA_ROOTS; do
        if [[ -d "$dir" ]]; then
            roots+=("$dir")
        fi
    done
    for dir in "${roots[@]}"; do
        avail="$(df -Pk "$dir" 2>/dev/null | awk 'NR == 2 { print $4 }')" || avail=""
        [[ "$avail" =~ ^[0-9]+$ ]] || continue
        if [[ -z "$min" ]] || (( avail < min )); then
            min="$avail"
        fi
    done
    [[ -n "$min" ]] || return 1
    printf '%s\n' "$min"
}

# release_images_ensure_space <floor GiB> <keep tags> <prefix>...
#
# Before a release's images are pulled or loaded: is there at least <floor> GiB free where
# image layers live? If not, release images other than the keep set are removed first and
# the disk is measured again. Returns 0 when there is room — or when the disk could not be
# measured at all, because failing to MEASURE pressure must never read as pressure — and 3
# when there is still too little, after printing what is free, what the floor is and how
# to change it. An empty keep set means nothing may be removed: the verdict stands alone.
release_images_ensure_space() {
    local floor_gb="$1" keep="$2"
    shift 2
    local need_kib=$(( floor_gb * 1048576 ))
    local free
    free="$(release_images_free_kib)" || free=""
    if [[ -z "$free" ]]; then
        warn "free disk for images could not be measured — the ${floor_gb} GiB floor was not checked"
        return 0
    fi
    if (( free >= need_kib )); then
        log "Free disk for images: $(_release_images_gib "$free") GiB (floor ${floor_gb} GiB)"
        return 0
    fi

    if [[ -n "${keep//[[:space:]]/}" ]] && (( $# > 0 )); then
        log "Only $(_release_images_gib "$free") GiB free for images, below the ${floor_gb} GiB floor — making room"
        release_images_prune "$keep" "$@" || true
        free="$(release_images_free_kib)" || free=""
        if [[ -z "$free" ]]; then
            warn "free disk for images could not be measured after making room — the floor was not checked"
            return 0
        fi
        if (( free >= need_kib )); then
            log "Free disk for images: $(_release_images_gib "$free") GiB (floor ${floor_gb} GiB)"
            return 0
        fi
    fi

    warn "not enough free disk for this release's images: $(_release_images_gib "$free") GiB free, the floor is ${floor_gb} GiB.
Free space on the host first (docker system df shows what Docker holds), or set
AI_COUNCIL_DEPLOY_MIN_FREE_GB lower if you know the release fits."
    return 3
}
