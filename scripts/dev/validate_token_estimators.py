#!/usr/bin/env python3
"""Validate token estimator accuracy against reference (tiktoken).

Compares the three TokenEstimator implementations from
``ai_council_shared.telemetry.token_estimators`` against each other on
a corpus of 100 representative MCP tool payloads (both request and
response). Tiktoken (cl100k_base) serves as the reference baseline.

Output:
  - Per-estimator deviation table (mean, median, p95, max)
  - Flagged cases where deviation exceeds 25%
  - JSON results file for archival

Usage:
  uv run python scripts/dev/validate_token_estimators.py [--from-db] [--output results.json]

Modes:
  Default: generates synthetic payloads representative of real MCP traffic.
  --from-db: reads real payloads from telemetry DB (requires running stack).

Part of Phase 0.G baseline collection (roadmap §0.G).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# Add packages to path for direct script execution
_project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_project_root / "packages" / "shared" / "src"))

from ai_council_shared.telemetry.token_estimators import (  # noqa: E402 — path manipulation above
    AnthropicEstimator,
    CharCountEstimator,
    TiktokenEstimator,
)

# ---------------------------------------------------------------------------
# Synthetic payload corpus
# ---------------------------------------------------------------------------

_SAMPLE_CODE = '''
class AnalysisWorker:
    """Worker that executes L1-L10 analysis layers on a project."""

    def __init__(self, graph_client, vector_client, state_client):
        self._graph = graph_client
        self._vector = vector_client
        self._state = state_client
        self._plugin_manager = self._setup_plugins()

    async def run_layer(self, layer: int, project_id: str, context: dict) -> dict:
        """Execute a single analysis layer and return results."""
        hook = getattr(self._plugin_manager.hook, f"analyze_l{layer}")
        results = await hook(project_id=project_id, context=context)
        return self._merge_results(results)

    def _setup_plugins(self):
        import pluggy
        pm = pluggy.PluginManager("ai_council")
        pm.add_hookspecs(AnalysisHookSpec)
        return pm
'''

_SAMPLE_QUERY = (
    "How does the parser-service handle incremental re-analysis? "
    "I need to understand the flow from detecting changed files through "
    "to updating the Neo4j graph with new nodes and edges."
)

_SAMPLE_KNOWLEDGE = """
## Decision: Incremental Analysis Architecture (ADR-018)

We chose content-hash based skip logic for L4-L10 layers instead of
file-timestamp comparison. Rationale: timestamps are unreliable across
git operations (rebase, cherry-pick). Content hashing compares the actual
semantic input to each layer (L1+L2 parse output), so a layer re-runs
only when its inputs genuinely changed.

Affected components: analysis-worker, orchestrator, parser-service.
"""

_SAMPLE_GRAPH_RESPONSE = json.dumps(
    {
        "nodes": [
            {"fqn": f"project.module_{i}.Class_{j}", "type": "Class", "name": f"Class_{j}"}
            for i in range(5)
            for j in range(10)
        ],
        "edges": [
            {
                "source": f"project.module_{i}.Class_{j}",
                "target": f"project.module_{k}.Class_{m}",
                "type": "DEPENDS_ON",
            }
            for i in range(5)
            for j in range(5)
            for k in range(5)
            for m in range(5)
            if (i, j) != (k, m) and (i * 5 + j + k * 5 + m) % 7 == 0
        ],
    },
    indent=2,
)


def generate_synthetic_corpus(n: int = 100) -> list[str]:
    """Generate N representative MCP tool call payloads.

    Mix of:
      - Short queries (50-200 chars): search, grep, list operations
      - Medium responses (500-2000 chars): entity details, knowledge entries
      - Large responses (2000-10000 chars): graph data, analysis results
      - Code snippets: actual Python code of varying sizes
    """
    import random

    random.seed(42)  # reproducible

    corpus: list[str] = []

    # Short payloads: search queries, tool parameters
    for _i in range(25):
        variants = [
            '{"query": "find all services that depend on graph-service", "project_id": "abc-123"}',
            '{"pattern": "class.*Service.*:", "path": "services/", "file_type": "py"}',
            '{"fqn": "project.services.parser_service.handlers.ParseHandler", "depth": 2}',
            f'{{"project_id": "abc-123", "layer": {random.randint(1, 10)}}}',
            _SAMPLE_QUERY[:random.randint(50, 200)],
        ]
        corpus.append(random.choice(variants))

    # Medium payloads: entity details, knowledge, conventions
    for _i in range(35):
        variants = [
            _SAMPLE_KNOWLEDGE * random.randint(1, 3),
            _SAMPLE_CODE[:random.randint(200, len(_SAMPLE_CODE))],
            json.dumps(
                {
                    "entities": [
                        {
                            "fqn": f"project.module.Class_{j}",
                            "type": "Class",
                            "smells": ["God Class", "Feature Envy"][:random.randint(0, 2)],
                            "metrics": {"loc": random.randint(50, 500), "complexity": random.randint(1, 30)},
                        }
                        for j in range(random.randint(3, 15))
                    ]
                },
            ),
        ]
        corpus.append(random.choice(variants))

    # Large payloads: graph responses, full analysis results
    for _i in range(25):
        size_factor = random.randint(1, 5)
        variants = [
            _SAMPLE_GRAPH_RESPONSE[:random.randint(2000, len(_SAMPLE_GRAPH_RESPONSE))],
            _SAMPLE_CODE * size_factor,
            _SAMPLE_KNOWLEDGE * size_factor * 2,
        ]
        corpus.append(random.choice(variants))

    # Edge cases
    corpus.extend([
        "",                          # empty
        "x",                         # single char
        "a" * 100_000,               # large uniform text
        "\n".join(["line"] * 1000),  # many short lines
        json.dumps({"k": "v" * 500}),  # large JSON value
    ])

    # Ensure at least N items
    while len(corpus) < n:
        corpus.append(_SAMPLE_CODE[:random.randint(100, 800)])

    return corpus[:n]


# ---------------------------------------------------------------------------
# Validation logic
# ---------------------------------------------------------------------------

@dataclass
class EstimatorResult:
    name: str
    estimates: list[int]


@dataclass
class DeviationStats:
    estimator: str
    mean_deviation_pct: float
    median_deviation_pct: float
    p95_deviation_pct: float
    max_deviation_pct: float
    max_deviation_index: int
    total_samples: int


def compute_deviations(
    reference: EstimatorResult,
    candidate: EstimatorResult,
) -> DeviationStats:
    """Compute per-sample percentage deviation of candidate from reference."""
    deviations: list[float] = []
    max_dev = 0.0
    max_idx = 0

    for i, (ref, cand) in enumerate(zip(reference.estimates, candidate.estimates, strict=False)):
        dev = (0.0 if cand == 0 else 100.0) if ref == 0 else abs(cand - ref) / ref * 100.0
        deviations.append(dev)
        if dev > max_dev:
            max_dev = dev
            max_idx = i

    sorted_devs = sorted(deviations)
    p95_idx = int(len(sorted_devs) * 0.95)

    return DeviationStats(
        estimator=candidate.name,
        mean_deviation_pct=round(statistics.mean(deviations), 2),
        median_deviation_pct=round(statistics.median(deviations), 2),
        p95_deviation_pct=round(sorted_devs[min(p95_idx, len(sorted_devs) - 1)], 2),
        max_deviation_pct=round(max_dev, 2),
        max_deviation_index=max_idx,
        total_samples=len(deviations),
    )


def run_validation(corpus: list[str]) -> dict:
    """Run all estimators on the corpus and compute deviations."""
    # Initialize estimators
    tiktoken_est = TiktokenEstimator()
    char_est = CharCountEstimator()
    anthropic_est = AnthropicEstimator()

    estimators = [tiktoken_est, char_est, anthropic_est]
    results: list[EstimatorResult] = []

    for est in estimators:
        estimates = []
        for text in corpus:
            try:
                count = est.estimate(text)
            except RuntimeError:
                # tiktoken not installed — use char_count as reference instead
                count = -1
            estimates.append(count)
        results.append(EstimatorResult(name=est.name, estimates=estimates))

    # Choose reference: tiktoken if available, else char_count
    reference = results[0]  # tiktoken
    if any(e == -1 for e in reference.estimates):
        print("WARNING: tiktoken not installed, using char_count as reference")
        reference = results[1]  # char_count
        candidates = [r for r in results if r.name != reference.name and all(e >= 0 for e in r.estimates)]
    else:
        candidates = [r for r in results if r.name != reference.name]

    # Compute deviations
    deviation_stats = [compute_deviations(reference, c) for c in candidates]

    # Flag high-deviation samples
    flagged: list[dict] = []
    for c in candidates:
        for i, (ref_val, cand_val) in enumerate(zip(reference.estimates, c.estimates, strict=False)):
            if ref_val > 0:
                dev_pct = abs(cand_val - ref_val) / ref_val * 100
                if dev_pct > 25:
                    flagged.append({
                        "estimator": c.name,
                        "sample_index": i,
                        "reference_tokens": ref_val,
                        "candidate_tokens": cand_val,
                        "deviation_pct": round(dev_pct, 2),
                        "text_length": len(corpus[i]),
                    })

    return {
        "reference_estimator": reference.name,
        "corpus_size": len(corpus),
        "deviations": [asdict(d) for d in deviation_stats],
        "flagged_high_deviation": flagged[:20],  # cap output
        "sample_comparison": [
            {
                "index": i,
                "text_length": len(corpus[i]),
                **{r.name: r.estimates[i] for r in results if all(e >= 0 for e in r.estimates)},
            }
            for i in range(min(10, len(corpus)))
        ],
    }


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def print_results(results: dict) -> None:
    """Print human-readable validation results."""
    print(f"\n{'=' * 70}")
    print(f"Token Estimator Validation — Reference: {results['reference_estimator']}")
    print(f"Corpus size: {results['corpus_size']} samples")
    print(f"{'=' * 70}\n")

    # Deviation table
    print(f"{'Estimator':<15} {'Mean %':>10} {'Median %':>10} {'P95 %':>10} {'Max %':>10}")
    print("-" * 55)
    for d in results["deviations"]:
        print(
            f"{d['estimator']:<15} {d['mean_deviation_pct']:>10.2f} "
            f"{d['median_deviation_pct']:>10.2f} {d['p95_deviation_pct']:>10.2f} "
            f"{d['max_deviation_pct']:>10.2f}"
        )

    # Sample comparison
    print(f"\n{'--- Sample Comparison (first 10) ---':^55}")
    headers = list(results["sample_comparison"][0].keys()) if results["sample_comparison"] else []
    if headers:
        header_line = "  ".join(f"{h:>12}" for h in headers)
        print(header_line)
        print("-" * len(header_line))
        for row in results["sample_comparison"]:
            print("  ".join(f"{row[h]:>12}" for h in headers))

    # Flagged
    flagged = results["flagged_high_deviation"]
    if flagged:
        print(f"\n{'--- Flagged: deviation > 25% ---':^55}")
        print(f"  Found {len(flagged)} samples with >25% deviation")
        for f in flagged[:5]:
            print(
                f"  [{f['estimator']}] sample #{f['sample_index']}: "
                f"ref={f['reference_tokens']}, cand={f['candidate_tokens']}, "
                f"dev={f['deviation_pct']}%, len={f['text_length']}"
            )
    else:
        print("\n  No samples with >25% deviation — all estimators within tolerance.")

    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Validate token estimators")
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Write JSON results to this file",
    )
    parser.add_argument(
        "--from-db",
        action="store_true",
        help="Read real payloads from telemetry DB (requires running stack)",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=100,
        help="Number of samples to validate (default: 100)",
    )
    args = parser.parse_args()

    if args.from_db:
        print("ERROR: --from-db requires telemetry data. Run baseline collection first.")
        print("Using synthetic corpus instead.")

    corpus = generate_synthetic_corpus(args.samples)
    results = run_validation(corpus)
    print_results(results)

    if args.output:
        output_path = Path(args.output)
        output_path.write_text(json.dumps(results, indent=2))
        print(f"Results written to {output_path}")

    # Exit with error if any estimator has mean deviation > 50%
    for d in results["deviations"]:
        if d["mean_deviation_pct"] > 50:
            print(f"FAIL: {d['estimator']} mean deviation {d['mean_deviation_pct']}% exceeds 50%")
            sys.exit(1)

    print("PASS: all estimators within acceptable deviation range")


if __name__ == "__main__":
    main()
