"""The base image bakes exactly the models the registry names — checked by executing it.

## The failure this prevents

`vector-service` runs with `HF_HUB_OFFLINE=1` and a model cache baked into its base image, so
that neither a build nor a customer's runtime ever reaches HuggingFace. Which models get baked
is a build argument (`MODEL_NAMES` in `services/vector-service/Dockerfile.base`), and which
models get LOADED is `ai_council_shared.embedding_model.every_model_in_use()`. Those are two
statements of one fact, in two files, in two languages.

Left alone they drift the first time a collection is moved to its own model, and the drift is
silent in the worst way: the image builds, the service starts, health goes green, and the first
search over that collection dies on a cache miss that `HF_HUB_OFFLINE=1` turns into an error
about a file nobody asked for. Nothing before that moment is wrong.

The argument cannot simply be deleted in favour of importing the registry: the base builds with
the context `services/vector-service`, because the repository root's `.dockerignore` excludes
the vendored model cache (it records the 29 GB context that entry was written to fix), and the
registry lives outside that context. So the duplicate is unavoidable and is made loud instead.

## Why the expected value is computed and not written down

Writing the model list here would move the drift rather than remove it — this file would become
the third place, and the person who forgot the Dockerfile would forget this too. The registry is
imported and executed; only the Dockerfile is parsed.
"""

from __future__ import annotations

import pathlib
import re
import shlex

import pytest
from ai_council_shared.embedding_model import every_model_in_use

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
DOCKERFILE = REPO_ROOT / "services" / "vector-service" / "Dockerfile.base"
BAKER = REPO_ROOT / "services" / "vector-service" / "bake_models.py"

_MODEL_NAMES = re.compile(r"^ARG\s+MODEL_NAMES=(?P<value>.+)$", re.MULTILINE)


def _baked_models() -> list[str]:
    match = _MODEL_NAMES.search(DOCKERFILE.read_text(encoding="utf-8"))
    assert match, (
        f"{DOCKERFILE.relative_to(REPO_ROOT)} declares no `ARG MODEL_NAMES` — either the build "
        f"stopped taking the model list this way, in which case this gate needs rewriting "
        f"rather than deleting, or the argument was lost and the image bakes a default"
    )
    # Two steps, as the build takes them: Docker unquotes the ARG into one value, and the RUN
    # line's `bake_models.py ${MODEL_NAMES}` word-splits that value into one argument per model.
    # Unquoting alone read `"a b"` as ONE model name — invisible while the set had one model.
    return [name for value in shlex.split(match.group("value").strip()) for name in value.split()]


class TestTheBakedSetMatchesTheRegistry:
    def test_every_model_in_use_is_baked(self) -> None:
        wanted = [model.name for model in every_model_in_use()]
        baked = _baked_models()
        missing = [name for name in wanted if name not in baked]
        assert not missing, (
            f"{missing} are loaded at runtime but not baked into the base image. The service "
            f"runs with HF_HUB_OFFLINE=1, so the first search over the collection using one of "
            f"these dies on a cache miss — after the image builds, the container starts and "
            f"health goes green. Add them to ARG MODEL_NAMES in "
            f"{DOCKERFILE.relative_to(REPO_ROOT)}."
        )

    def test_nothing_is_baked_that_nothing_loads(self) -> None:
        """The other direction, and it is not tidiness.

        A stale name in the argument is weight in an image every customer downloads, and it is
        also a claim: somebody reading the Dockerfile would conclude that model is in use. The
        e5-large checkpoint alone is 2.2 GB.
        """
        wanted = {model.name for model in every_model_in_use()}
        extra = [name for name in _baked_models() if name not in wanted]
        assert not extra, (
            f"{extra} are baked into the base image and loaded by nothing. Remove them from "
            f"ARG MODEL_NAMES, or add the collection that uses them to the registry."
        )

    def test_there_is_something_to_check(self) -> None:
        """Guard against a parse that quietly yields nothing and passes both tests above."""
        assert _baked_models(), "no models parsed out of the Dockerfile — the regex missed"
        assert every_model_in_use(), "the registry names no models at all"


class TestTheBakerIsWiredToTheArgument:
    def test_the_dockerfile_passes_the_names_to_the_baker(self) -> None:
        """The argument must actually REACH the script.

        `ARG MODEL_NAMES` that nothing expands is the vacuous version of this gate: the
        declaration agrees with the registry, the build bakes whatever the script defaults to,
        and both tests above stay green.
        """
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        assert "bake_models.py ${MODEL_NAMES}" in dockerfile, (
            "the model names are declared but never handed to bake_models.py, so what gets "
            "baked is decided somewhere this gate cannot see"
        )

    def test_the_baker_refuses_an_empty_list(self) -> None:
        """An unset build argument must fail the build, not bake nothing successfully."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("_bake_models_under_test", BAKER)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except ImportError as exc:  # pragma: no cover - fastembed missing on this host
            pytest.skip(f"bake_models needs fastembed importable: {exc}")
        assert module.main([]) == 1
        assert module.main(["   "]) == 1
