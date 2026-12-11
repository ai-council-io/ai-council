#!/usr/bin/env bash
# Make the embedding model available to host-side runs (AM-8.2.b).
#
# The model is baked into the vector-service base image on purpose, so neither the build nor
# the runtime ever reaches HuggingFace (see the knowledge entry "vector-service: embedding
# model pre-baked into base image"). That is right for the services and leaves host-side tools
# — notably the retrieval benchmark's vector adapter — with no model at all.
#
# So this copies it OUT of the image rather than downloading it. No network, and the bytes are
# provably the same ones the services use, which is the whole point: a benchmark column
# measured with a different model would not describe this system.
#
# The alternative was a stub embedder. That would produce a column that measures nothing while
# looking exactly like a measurement, which is worse than an absent column.

set -euo pipefail

CACHE="${AI_COUNCIL_FASTEMBED_CACHE:-$HOME/.cache/ai-council-fastembed}"
IMAGE_CACHE=/opt/fastembed_cache
COMPOSE_FILE="${COMPOSE_FILE:-infrastructure/docker-compose.yml}"

# Freshness is "every model the registry names LOADS from this cache, offline" — not "the
# directory has something in it".
#
# The old check was the latter, and it is wrong exactly when it matters most. The
# collections no longer all share one model (ADR-081), so a cache filled before the second
# one existed passes a non-empty test, the benchmark runs, and every number it prints
# describes the PREVIOUS model while looking like a measurement of the current one. A stub
# embedder was rejected for this benchmark on the same grounds: a column that measures
# nothing and looks like a measurement is worse than an absent one.
cache_is_complete() {
  [ -d "$CACHE" ] || return 1
  FASTEMBED_CACHE_PATH="$CACHE" HF_HUB_OFFLINE=1 uv run --quiet python - <<'PROBE' 2>/dev/null
import sys

from ai_council_shared.embedding_model import every_model_in_use
from fastembed import TextEmbedding
from vector_service.model_sources import register_if_custom

for model in every_model_in_use():
    try:
        register_if_custom(model.name)
        next(iter(TextEmbedding(model_name=model.name).embed(["probe"])))
    except Exception as exc:  # noqa: BLE001 - a freshness probe, not a library
        print(f"{model.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
sys.exit(0)
PROBE
}

if cache_is_complete; then
  echo "Every model the registry names is already present: $CACHE"
  du -sh "$CACHE"
  exit 0
fi
echo "Cache absent or missing a model the registry names — refreshing from the image"

# A running container is enough and is the cheap path. Falling back to a throwaway container
# means this works even with the stack down.
CID="$(docker compose -f "$COMPOSE_FILE" ps -q vector-service 2>/dev/null || true)"
CREATED=""
if [ -z "$CID" ]; then
  IMAGE="$(docker compose -f "$COMPOSE_FILE" config --images 2>/dev/null \
    | grep -m1 vector-service || true)"
  if [ -z "$IMAGE" ]; then
    echo "Cannot find the vector-service image. Build it first:" >&2
    echo "  docker compose -f $COMPOSE_FILE build vector-service" >&2
    exit 1
  fi
  echo "vector-service is not running; creating a throwaway container from $IMAGE"
  CID="$(docker create "$IMAGE")"
  CREATED=1
fi

mkdir -p "$CACHE"
echo "Copying $IMAGE_CACHE from $CID -> $CACHE"
docker cp "$CID:$IMAGE_CACHE/." "$CACHE/"

if [ -n "$CREATED" ]; then
  docker rm -f "$CID" >/dev/null
fi

if [ -z "$(ls -A "$CACHE" 2>/dev/null)" ]; then
  echo "Copy produced nothing — refusing to report success." >&2
  exit 1
fi

echo "Done."
du -sh "$CACHE"
echo
echo "Point runs at it with:"
echo "  export FASTEMBED_CACHE_PATH=$CACHE"
