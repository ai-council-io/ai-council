#!/usr/bin/env bash
# Build (and, if DOCKER_REGISTRY is set, push) the vector-service base image:
# slim Python + uv + the pre-downloaded fastembed embedding model baked in.
#
# Run this ONLY when the embedding model or the fastembed version changes.
# Normal releases reuse the pushed base and never contact
# HuggingFace. This script is the ONE place HF is ever touched — and only when
# the local ./model cache is missing.
#
# Usage:
#   bash scripts/build-vector-base.sh
#
# Registry credentials are loaded from infrastructure/.env.docker — the SAME
# file the release build uses — so nothing has to be passed by hand. Without
# that file (and no DOCKER_REGISTRY in the env) the base is built locally only.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
SVC_DIR="$ROOT_DIR/services/vector-service"
MODEL_DIR="$SVC_DIR/model"
# Tag by the BAKED SET's generation, not by a model and not by the release. It stopped naming
# a model when the image began baking more than one: a tag that spells one of two models is a
# claim that is half true, and it had to be kept identical in five files.
MODEL_TAG="models-3"
LOCAL_IMAGE="ai-council/vector-base:$MODEL_TAG"
# Keep in lock-step with services/vector-service config + uv.lock.
FASTEMBED_VERSION="0.8.0"
# Which models to bake is READ FROM THE REGISTRY, not written here — see
# packages/shared/src/ai_council_shared/embedding_model.py. The Dockerfile takes them as a
# build argument because its context cannot reach that module (the root .dockerignore excludes
# the vendored cache the base needs), and a unit test executes the registry against the
# Dockerfile so the two cannot drift.
MODEL_NAMES="$(cd "$ROOT_DIR" && uv run --quiet python -c \
    'from ai_council_shared.embedding_model import every_model_in_use
print(" ".join(m.name for m in every_model_in_use()))')"
echo "==> models from the registry: $MODEL_NAMES"

# Reuse the release build's registry credentials (DOCKER_REGISTRY / DOCKER_USERNAME /
# DOCKER_PASSWORD) so nothing needs to be prescribed. Same source of truth as
# the release build. Absent file → fall back to whatever's in the env.
ENV_FILE="$ROOT_DIR/infrastructure/.env.docker"
if [ -f "$ENV_FILE" ]; then
    echo "==> Loading registry credentials from $ENV_FILE"
    # shellcheck disable=SC1090
    source "$ENV_FILE"
fi

# 1. Ensure the model files exist locally (one-off HF fetch into the gitignored
#    ./model dir). Skipped when already present — e.g. extracted from a running
#    image, or fetched on a previous run.
# The baker verifies by LOADING each model offline, so running it against the local cache both
# fills what is missing and proves what is there. A directory test could not tell a complete
# model from a half-fetched one, which is the failure that ships when there are two.
echo "==> Ensuring the local cache holds every model ($MODEL_DIR)"
mkdir -p "$MODEL_DIR"
docker run --rm \
    -v "$MODEL_DIR:/out" \
    -v "$SVC_DIR/bake_models.py:/bake/bake_models.py:ro" \
    -v "$SVC_DIR/src/vector_service/model_sources.py:/bake/model_sources.py:ro" \
    python:3.11-slim sh -c "
        pip install --no-cache-dir 'fastembed==$FASTEMBED_VERSION' >/dev/null &&
        FASTEMBED_CACHE_PATH=/out PYTHONPATH=/bake python /bake/bake_models.py $MODEL_NAMES
    "

# 2. Build the base image (no network — just COPYs the local model).
echo "==> Building $LOCAL_IMAGE"
# no-security-refresh: the same Ubuntu base the release build uses — no apk layer.
docker build -f "$SVC_DIR/Dockerfile.base" \
    --build-arg "MODEL_NAMES=$MODEL_NAMES" \
    -t "$LOCAL_IMAGE" "$SVC_DIR"

# 3. Push to the registry so release builds + other hosts reuse it. Logs in the
#    same way the release build does (password-stdin) using the loaded credentials.
if [ -n "${DOCKER_REGISTRY:-}" ]; then
    REMOTE_IMAGE="$DOCKER_REGISTRY/ai-council/vector-base:$MODEL_TAG"
    if [ -n "${DOCKER_USERNAME:-}" ] && [ -n "${DOCKER_PASSWORD:-}" ]; then
        echo "==> docker login $DOCKER_REGISTRY"
        echo "$DOCKER_PASSWORD" | docker login "$DOCKER_REGISTRY" \
            --username "$DOCKER_USERNAME" --password-stdin
    fi
    echo "==> Tagging + pushing $REMOTE_IMAGE"
    docker tag "$LOCAL_IMAGE" "$REMOTE_IMAGE"
    docker push "$REMOTE_IMAGE"
    echo "==> Pushed $REMOTE_IMAGE"
else
    echo "==> No DOCKER_REGISTRY (create $ENV_FILE or set it in the env) — built locally only ($LOCAL_IMAGE), not pushed."
fi
