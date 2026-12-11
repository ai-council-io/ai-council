"""What a build may add to graph-service (ADR-230): its own gRPC services and its own judgement of an entry's tags.

`GraphExtension`'s own methods are the open behaviour: no services of its own, and no write refused. The build's
extension — an instance of a subclass found by `ai_council_shared.extensions.load_extension` — is loaded once per
process by `build_extension`; `main._serve_grpc` asks it first, so an extension that is present and broken stops
the service at start rather than at its first write.

`build_tags_refusal` is the one place the knowledge write roads ask it, right beside
`defect_tags.defect_tags_refusal` and with the same arguments; the gate
`test_every_write_that_sets_tags_asks_the_build_s_tag_check` holds that every road that sets tags does.

What it does not do:
- It does not replace the defect check: the roads ask that first, and the build's check only when it passed.
- It is not asked on import, for the reason the defect check's gate gives (a refusal would stop a whole restore).
- It does not classify a refusal: the extension returns a dict carrying `error` and one marker of
  `rpc_replies._REFUSAL_STATUS` (`invalid` when the writer fixes it), and the servicer raises that status.
"""

from __future__ import annotations

import functools
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from ai_council_shared.extensions import load_extension

if TYPE_CHECKING:
    from graph_service.domain.knowledge.defect_tags import StoredEntry
    from graph_service.repository import Neo4jRepository


class GraphExtension:
    """The contract a build's extension keeps; built with no arguments."""

    def tags_refusal(
        self, tags: Sequence[str], *, fqn: str, title: str | None, stored: StoredEntry | None,
    ) -> dict[str, Any] | None:
        """The refusal of a write leaving the entry with these tags and this title; None when it may be written.

        ``tags`` and ``title`` are what the entry will carry after the write; ``stored`` is the entry before it,
        None for a new one.
        """
        del tags, fqn, title, stored
        return None

    def grpc_handlers(self, repository: Neo4jRepository) -> Sequence[object]:
        """gRPC servicers served beside the open one, on the same port and under the same wrappers."""
        del repository
        return ()


@functools.cache
def build_extension() -> GraphExtension:
    """This build's extension, loaded once; the contract itself when the build has none."""
    return load_extension("graph_service", GraphExtension)


def build_tags_refusal(
    tags: Iterable[str] | None, fqn: str = "", *, title: str | None, stored: StoredEntry | None,
) -> dict[str, Any] | None:
    """The build's refusal of a write of tags; None when it may be written.

    Takes what `defect_tags_refusal` takes: ``tags`` and ``title`` as the write sends them, None keeping the
    stored ones, and hands the extension what the entry will carry after the write.
    """
    if tags is None:
        tags = stored.tags if stored is not None else ()
    if title is None and stored is not None:
        title = stored.title
    return build_extension().tags_refusal(tuple(tags), fqn=fqn, title=title, stored=stored)
