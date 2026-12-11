"""Every test leaves the embedding-model registry as it found it.

`ai_council_shared.embedding_model._MODEL_BY_COLLECTION` is process state that tests edit to stand
up a move between models. An edit undone with `pop` instead of `monkeypatch` was harmless while the
registry was empty, and stopped being harmless the day it was not (KC-2.26 registered
`multilingual-e5-large` for knowledge): a fixture that popped the knowledge key on exit erased the
shipped registration for every test after it in the same worker, and two tests that only passed
on the erased registry stayed green — in one order. The failure moved with `-n 4` scheduling.

So the check is not a review habit but these two hooks: the registry is read before the first
fixture of a test is set up and compared after the last one is torn down — a fixture would run
inside that window, before `monkeypatch` (set up earlier by other autouse fixtures) has undone
anything. A test that leaks is failed by name in its teardown, and the registry is restored.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest
from ai_council_shared import embedding_model

_BEFORE = pytest.StashKey[dict[str, embedding_model.EmbeddingModel]]()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, None, None]:
    item.stash[_BEFORE] = dict(embedding_model._MODEL_BY_COLLECTION)  # noqa: SLF001
    return (yield)


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, None, None]:
    result = yield
    before = item.stash.get(_BEFORE, None)
    registry = embedding_model._MODEL_BY_COLLECTION  # noqa: SLF001
    if before is not None and registry != before:
        after = dict(registry)
        registry.clear()
        registry.update(before)
        pytest.fail(
            f"{item.nodeid} left the embedding-model registry changed: {before} -> {after}; edit it "
            f"through monkeypatch.setitem / delitem so it is undone",
            pytrace=False,
        )
    return result
