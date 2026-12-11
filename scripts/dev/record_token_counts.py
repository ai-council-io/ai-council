"""Record REAL token counts for a corpus of this project's own text, once.

The estimator in `mcp_server/tools/response_budget.py` must never report FEWER tokens than a
response actually costs — an under-estimate is what lets an assembled answer cross the client's
cap and arrive as unparseable JSON. "Never below" is only checkable against counts that were
MEASURED rather than derived from the same ratios the estimator uses, so this script records
them and the fixture is committed.

## What the counts ARE, stated because it bounds every conclusion drawn from them

`cl100k_base` (OpenAI's BPE, via `tiktoken`) — NOT the tokenizer the MCP client counts with,
which is not public. It is a PROXY, chosen because it is the only real tokenizer available
offline here, and it is used in one direction only: the estimator must stay above it with a
margin, so a proxy that is systematically a little different does not silently invert the
guarantee. The margin, not the proxy, is what carries the safety.

Run (network, once):  uv run --with tiktoken --no-project python scripts/dev/record_token_counts.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
#: The knowledge export of this repository's own project the counts were taken from (2026-07-08); the
#: export names its file after the project's id, which differs per installation.
BUNDLE_GLOB = ".claude/ai-council-knowledge-ai_council-*-20260708.json"
OUT = REPO / "tests/unit/test_mcp_server/fixtures/token_counts.json"
#: Long enough to be representative of a rendered block, short enough that the fixture stays
#: readable in a diff. A prefix of real text is still real text.
SAMPLE_CHARS = 3_000


def _bundle_file() -> Path:
    found = next(REPO.glob(BUNDLE_GLOB), None)
    if found is None:
        raise SystemExit(f"no knowledge export matching {BUNDLE_GLOB} under {REPO}")
    return found


def _samples() -> list[dict[str, str]]:
    bundle = json.loads(_bundle_file().read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []

    # Convention bodies: English prose with code fences, tables and grep signatures — what
    # `check_conventions_before_editing` actually renders.
    for c in sorted(bundle["conventions"], key=lambda c: -len(c.get("description") or ""))[:12]:
        body = (c.get("description") or "")[:SAMPLE_CHARS]
        if len(body) > 400:
            out.append({"id": f"convention:{c.get('name', '')}"[:80], "text": body})

    # Knowledge bodies: this project works in Russian, so half the corpus is Cyrillic — the
    # case `len(text) // 4` under-counts by more than two to one.
    cyr = [
        e for e in bundle["knowledge_entries"]
        if sum(1 for ch in (e.get("content") or "")[:2000] if "\u0400" <= ch <= "\u04ff") > 400
    ]
    for e in sorted(cyr, key=lambda e: -len(e.get("content") or ""))[:12]:
        out.append({"id": f"knowledge:{e.get('title', '')}"[:80],
                    "text": (e.get("content") or "")[:SAMPLE_CHARS]})

    # The densest ASCII this surface emits: FQNs are 32 hex characters with no word boundary,
    # and a BPE splits them into many more tokens than prose of the same length. This is the
    # sample a 4-chars-per-token constant is most likely to under-count.
    fqns = "\n".join(
        f'    <unread_rule name="{e.get("fqn", "")}">body not delivered</unread_rule>'
        for e in bundle["knowledge_entries"][:60]
    )[:SAMPLE_CHARS]
    out.append({"id": "rendered:fqn-dense", "text": fqns})

    # And the envelope itself, which is neither prose nor identifiers.
    out.append({"id": "rendered:xml-envelope", "text": (
        "<convention_check>\n"
        + "\n".join(
            f'  <path file="services/x/y_{i}.py">\n'
            f'    <problem source="ai-council" kind="long_method" severity="medium" />\n'
            f"  </path>" for i in range(40)
        )
        + "\n</convention_check>"
    )[:SAMPLE_CHARS]})
    return out


def main() -> int:
    try:
        # Not a repository dependency, deliberately: the fixture is COMMITTED, so only this
        # script ever needs the library and it is fetched for the run by
        # `uv run --with tiktoken`. Declaring it would put a tokenizer in every service image.
        import tiktoken  # pyright: ignore[reportMissingImports]
    except ImportError:
        print("tiktoken is required to RECORD counts; the fixture is committed, "
              "so tests never need it", file=sys.stderr)
        return 2
    enc = tiktoken.get_encoding("cl100k_base")
    rows = [
        {"id": s["id"], "text": s["text"], "tokens_cl100k": len(enc.encode(s["text"]))}
        for s in _samples()
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "encoding": "cl100k_base",
                "recorded_by": "scripts/dev/record_token_counts.py",
                "note": (
                    "REAL counts from tiktoken cl100k_base — a proxy for the MCP client's "
                    "tokenizer, which is not public. Used in one direction: the estimator must "
                    "stay ABOVE these with a margin."
                ),
                "samples": rows,
            },
            ensure_ascii=False, indent=1,
        ) + "\n",
        encoding="utf-8",
    )
    print(f"recorded {len(rows)} samples -> {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
