"""Pluggable token-count estimators.

Three implementations with a common :class:`TokenEstimator` protocol:

- :class:`CharCountEstimator` — ``len(text) // 4`` heuristic, zero dependencies.
- :class:`TiktokenEstimator` — uses the optional ``tiktoken`` package
  (OpenAI-style BPE). Lazy-imported; instantiation never fails, but calling
  :meth:`estimate` without the library installed raises ``RuntimeError``.
- :class:`AnthropicEstimator` — uses the optional ``anthropic`` SDK's
  ``count_tokens`` helper if available. Falls back to ``ceil(len(text) / 4 * 1.15)``
  when the library is absent — Anthropic tokens are typically ~15% denser than
  the 4-chars-per-token OpenAI heuristic for English prose.

Neither ``tiktoken`` nor ``anthropic`` are declared as hard dependencies of
``ai-council-shared``; callers (mcp-server) pick the estimator that matches
their environment. ``CharCountEstimator`` is always safe.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, ClassVar, Protocol, runtime_checkable

if TYPE_CHECKING:
    pass


@runtime_checkable
class TokenEstimator(Protocol):
    """Protocol: estimate token count for a text string."""

    name: ClassVar[str]

    def estimate(self, text: str) -> int:
        """Return an estimated non-negative token count for ``text``."""
        ...


class CharCountEstimator:
    """Simple len(text) // 4 fallback. Always available, zero deps."""

    name: ClassVar[str] = "char_count"

    def estimate(self, text: str) -> int:
        if not text:
            return 0
        return len(text) // 4


class TiktokenEstimator:
    """Estimator backed by the optional ``tiktoken`` library.

    Uses the ``cl100k_base`` encoding by default (GPT-4 / GPT-3.5-turbo).
    Instantiation never fails even if ``tiktoken`` is missing — the error
    is raised only when :meth:`estimate` is actually called. This lets
    callers keep a single instance around and short-circuit to a fallback
    estimator at call time.
    """

    name: ClassVar[str] = "tiktoken"

    def __init__(self, encoding: str = "cl100k_base") -> None:
        self._encoding_name = encoding
        self._encoding: object | None = None
        self._import_error: Exception | None = None
        try:
            import tiktoken  # type: ignore[import-not-found]  # noqa: PLC0415 — lazy optional import

            self._encoding = tiktoken.get_encoding(encoding)
        except Exception as exc:  # pragma: no cover — exercised in tests via mock
            self._import_error = exc

    def estimate(self, text: str) -> int:
        if self._encoding is None:
            raise RuntimeError(
                "tiktoken not installed — install extra 'tiktoken' to use TiktokenEstimator",
            )
        if not text:
            return 0
        # tiktoken.Encoding.encode returns list[int]
        return len(self._encoding.encode(text))  # type: ignore[attr-defined]


class AnthropicEstimator:
    """Estimator backed by the optional ``anthropic`` SDK.

    Uses ``anthropic.Anthropic().count_tokens(text)`` when the library is
    installed. When it is not, falls back to ``ceil(len(text) / 4 * 1.15)``
    because Anthropic's BPE packs English prose ~15% denser than the plain
    4-chars-per-token heuristic. The fallback is documented so callers can
    set expectations.
    """

    name: ClassVar[str] = "anthropic"

    def __init__(self) -> None:
        self._client: object | None = None
        try:
            from anthropic import (  # type: ignore[import-not-found]  # noqa: PLC0415 — lazy optional import
                Anthropic,
            )

            self._client = Anthropic()
        except Exception:  # pragma: no cover
            # Missing lib or no API key — stay in fallback mode.
            self._client = None

    def estimate(self, text: str) -> int:
        if not text:
            return 0
        client = self._client
        if client is None:
            return max(1, math.ceil(len(text) / 4 * 1.15))
        counter = getattr(client, "count_tokens", None)
        if counter is None:
            return max(1, math.ceil(len(text) / 4 * 1.15))
        try:
            result = counter(text)
        except Exception:  # pragma: no cover — network/offline fallback
            return max(1, math.ceil(len(text) / 4 * 1.15))
        # ``count_tokens`` may be sync (int) or return an object with ``.input_tokens``
        if isinstance(result, int):
            return result
        tokens = getattr(result, "input_tokens", None)
        if isinstance(tokens, int):
            return tokens
        return max(1, math.ceil(len(text) / 4 * 1.15))


__all__ = [
    "AnthropicEstimator",
    "CharCountEstimator",
    "TiktokenEstimator",
    "TokenEstimator",
]
