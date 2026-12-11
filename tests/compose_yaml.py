"""Read a docker compose file the way a test needs it: YAML plus the tags compose adds.

Compose files may carry `!reset` and `!override` (compose >= 2.24), which `yaml.safe_load`
refuses with a ConstructorError. `infrastructure/docker-compose.images.yml` uses `!reset` to
take `build:` away, so every test that reads `infrastructure/docker-compose*.yml` reads it here.

What this does NOT do: merge files. A tagged value is returned as the plain value the tag
carries (`!reset null` reads as None, `!override [...]` as the list), which is what a test
reading ONE file sees; how compose merges it into the files before it is not modelled.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

COMPOSE_TAGS = ("!reset", "!override")


class _ComposeLoader(yaml.SafeLoader):
    """`yaml.SafeLoader` that reads compose's own tags as the node they are written on."""


def _plain(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node) if node.value not in ("", "null", "~") else None
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    raise yaml.constructor.ConstructorError(None, None, f"unexpected node {node!r}", node.start_mark)


for _tag in COMPOSE_TAGS:
    _ComposeLoader.add_constructor(_tag, _plain)


def load_compose_text(text: str) -> Any:
    return yaml.load(text, Loader=_ComposeLoader)  # noqa: S506 — a SafeLoader subclass


def load_compose(path: Path) -> dict:
    return load_compose_text(path.read_text(encoding="utf-8")) or {}


def reset_keys(path: Path, service: str) -> set[str]:
    """The keys a service of this one file takes away with `!reset`, read off the YAML nodes."""
    root = yaml.compose(path.read_text(encoding="utf-8"), Loader=_ComposeLoader)
    services = _child(root, "services")
    entry = _child(services, service) if services is not None else None
    if not isinstance(entry, yaml.MappingNode):
        return set()
    return {key.value for key, value in entry.value if value.tag == "!reset"}


def _child(node: yaml.Node | None, key: str) -> yaml.Node | None:
    if not isinstance(node, yaml.MappingNode):
        return None
    for name, value in node.value:
        if name.value == key:
            return value
    return None
