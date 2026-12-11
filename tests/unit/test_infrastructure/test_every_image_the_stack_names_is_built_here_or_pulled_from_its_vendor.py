"""Every image the stack's compose files name is built from this tree or pulled from its vendor (OC-D31).

An `ai-council/` image with no `build:` beside it is made somewhere this tree does not reach — a
fork, a script with a private address, a registry only we can push to. Whoever has only this tree
cannot start the stack then: the Temporal images were exactly that until 2026-12-08.

What this does not see: an `ai-council/` image named outside these two compose files (an overlay
renames images on purpose and is judged by its own gate); whether a vendor image exists — a pin
nobody can pull fails at the pull, not here.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
COMPOSE_FILES = ("infrastructure/docker-compose.yml", "infrastructure/docker-compose.infra.yml")
OURS = "ai-council/"


def images_made_elsewhere(services: Mapping[str, Mapping[str, object]]) -> list[str]:
    return sorted(
        f"{name}: {service['image']}"
        for name, service in services.items()
        if str(service.get("image", "")).startswith(OURS) and "build" not in service
    )


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_no_image_of_ours_is_made_outside_this_tree(compose: str) -> None:
    services = yaml.safe_load((REPO / compose).read_text())["services"]

    assert images_made_elsewhere(services) == []


def test_the_judge_tells_a_built_image_and_a_vendor_image_from_one_made_elsewhere() -> None:
    services = {
        "built": {"image": "ai-council/api-gateway:latest", "build": {"context": ".."}},
        "vendor": {"image": "temporalio/auto-setup:1.29.7"},
        "elsewhere": {"image": "ai-council/temporal-server:1.29.7-cve2"},
    }

    assert images_made_elsewhere(services) == ["elsewhere: ai-council/temporal-server:1.29.7-cve2"]
