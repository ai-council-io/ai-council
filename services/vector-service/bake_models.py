"""Fetch and verify every embedding model this deployment will load. Runs inside the build.

## Why it takes the names as arguments, and what keeps them honest

"Which models does the image need" has an answer in the code —
`ai_council_shared.embedding_model.every_model_in_use()` — and importing it here would be
better than being told. It is not possible: the base image builds with the context
`services/vector-service` so that the vendored model cache reaches it (the repository root's
`.dockerignore` excludes that directory, for reasons it records at length), and the registry
lives outside that context.

So the names arrive as arguments, and the duplicate is made loud instead of trusted:
`tests/unit/test_vector/test_the_image_bakes_what_the_registry_names.py` EXECUTES the registry
and fails when `MODEL_NAMES` in the Dockerfile disagrees with it. Without that gate this is the
shape the repository keeps finding at the bottom of its defects — a list rewritten beside the
registry it was derived from — and it would drift silently: the image builds, the service
starts, and the first search over the collection whose model was not baked dies on a cache miss
that `HF_HUB_OFFLINE=1` turns into an error about a file nobody asked for.

`model_sources` is copied in whole and imported directly rather than installed: it imports
`fastembed` lazily and nothing else, so it loads in a bare venv. It is the same file the
runtime uses — a second copy of "where does this checkpoint's ONNX live" is how an image ends
up baking a different model from the one the service loads.

## Why the check is a LOAD and not a directory test

The previous version asserted `test -d /opt/fastembed_cache/models--qdrant--…`, which encodes
fastembed's internal cache layout in a Dockerfile and answers a weaker question. Loading the
model offline answers the one that matters — can the runtime, with `HF_HUB_OFFLINE=1`, actually
produce a vector — and it caught nothing more than the directory test only because there was
one model. With two, a half-fetched second model is exactly the failure that would otherwise
ship: the directory exists, the weights do not, and the service dies on the first request.
"""

from __future__ import annotations

import sys
import time

from fastembed import TextEmbedding

try:
    # Inside the build image the module is COPYed in flat next to this file, so the package it
    # normally lives in does not exist there.
    from model_sources import register_if_custom  # pyright: ignore[reportMissingImports]
except ImportError:
    # In the repository it is where it belongs, and this is the branch a type checker and a
    # test both take. Two spellings of one import rather than a `sys.path` edit, because the
    # dual shape is a real fact about this file and hiding it in path manipulation is how the
    # image and the repo end up loading two different modules.
    from vector_service.model_sources import register_if_custom

#: Attempts per model before the build fails. The fetch is the one network step of this image
#: and a constrained link (a task stand, CI behind a VPN) recovers on its own — measured
#: 2026-07-29, a single HF request took 34.9 s during a dip. What it needs is patience.
_ATTEMPTS = 4


def _fetch(name: str) -> None:
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            register_if_custom(name)
            TextEmbedding(model_name=name)
        except Exception as exc:  # noqa: BLE001 — a build step reporting, not a library
            if attempt == _ATTEMPTS:
                print(f"!! {name}: giving up after {attempt} attempts: {exc}", flush=True)
                raise
            wait = attempt * 15
            print(f"   {name}: attempt {attempt} failed ({exc}) — retrying in {wait}s",
                  flush=True)
            time.sleep(wait)
        else:
            return


def main(argv: list[str]) -> int:
    wanted = [name for name in argv if name.strip()]
    if not wanted:
        print("!! no model names given — the build argument reached this empty", flush=True)
        return 1

    print(f"==> baking {len(wanted)} model(s): {', '.join(wanted)}", flush=True)
    for name in wanted:
        print(f"--> {name}", flush=True)
        _fetch(name)

    # Verification is a SECOND pass, offline, after every fetch — not a side effect of the
    # fetch loop. A model that only loads while the network is up is a model that will not load
    # in the image, and the fetch above cannot tell the two apart.
    import os

    os.environ["HF_HUB_OFFLINE"] = "1"
    for name in wanted:
        register_if_custom(name)
        embedder = TextEmbedding(model_name=name)
        vector = next(iter(embedder.embed(["verification"])))
        print(f"    ok offline, {len(vector)} dims", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
