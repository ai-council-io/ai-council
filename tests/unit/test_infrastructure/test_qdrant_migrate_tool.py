"""Gates on the logical Qdrant migration tool.

``scripts/qdrant_migrate.py`` dumps every collection out of the running Qdrant
and loads it into the version being shipped. It exists because the vendor's
in-place path needs one container per intermediate minor, and this product ships
to air-gapped sites as a single image bundle where five extra Qdrant images cost
~930 MB and ~350 CRITICAL/HIGH findings in the customer's scan — for tooling
that is never deployed.

Nothing here talks to Qdrant; these are the properties that must not be edited
away between the runs that DO. The full round-trip (207,920 points, 1.13.6 →
1.19.0) was verified by content digest and by identical search output on
2026-08-11.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOL = REPO_ROOT / "scripts" / "qdrant_migrate.py"


def _source() -> str:
    return TOOL.read_text()


def _tree() -> ast.Module:
    return ast.parse(_source())


def test_the_tool_imports_only_the_standard_library() -> None:
    """An air-gapped host has python3 and nothing else.

    Requiring qdrant-client (or anything from PyPI) would make the migration
    depend on the very thing that is hardest to arrange at a customer site.
    """
    stdlib_only = {
        "argparse", "gzip", "hashlib", "json", "re", "sys", "urllib", "pathlib",
        "typing", "collections", "__future__",
    }
    offenders: list[str] = []
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Import):
            offenders += [a.name for a in node.names if a.name.split(".")[0] not in stdlib_only]
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root not in stdlib_only:
                offenders.append(node.module)
    assert not offenders, (
        f"qdrant_migrate.py imports non-stdlib modules {sorted(set(offenders))}. It must run on a "
        f"host that has only python3 — no pip, no uv, no qdrant-client."
    )


def test_counting_is_exact_everywhere() -> None:
    """Never ask Qdrant for an estimate when deciding whether data survived.

    ``points_count`` on the collection info is an ESTIMATE. It reported
    plausible numbers for a store that had lost 99% of its points, which is how
    a destroyed database passed for a healthy one.
    """
    src = _source()
    assert '"exact": True' in src or '{"exact": True}' in src, (
        "the tool must count points with exact=True"
    )
    assert "points_count" not in src.split("WHAT MUST NOT BE LOST")[-1].split('"""')[-1], (
        "points_count is an estimate and must not drive any decision in the tool body"
    )


def test_verification_compares_content_not_just_counts() -> None:
    """Two stores with equal counts can still differ; the digest is the check.

    Asserted STRUCTURALLY, on the AST. An earlier version of this test looked
    for the word "digest" in the function body and stayed green when the
    comparison itself was replaced by ``if False:`` — the name survives in the
    assignment above it. A gate that cannot fail is worse than no gate, because
    it is mistaken for one.
    """
    assert "sha256" in _source(), "verification must hash point content"
    verify = next(
        (n for n in ast.walk(_tree()) if isinstance(n, ast.FunctionDef) and n.name == "cmd_verify"),
        None,
    )
    assert verify is not None, "cmd_verify disappeared"

    def _compares_digest(node: ast.AST) -> bool:
        """A Compare between a bare `digest` and the dump's stored digest."""
        if not isinstance(node, ast.Compare):
            return False
        names = {
            n.id for n in ast.walk(node) if isinstance(n, ast.Name)
        } | {
            n.slice.value
            for n in ast.walk(node)
            if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
            and isinstance(n.slice.value, str)
        }
        return "digest" in names

    assert any(_compares_digest(n) for n in ast.walk(verify)), (
        "cmd_verify must actually COMPARE the recomputed digest against the dump's — "
        "equal point counts do not mean equal content"
    )
    assert any(
        isinstance(n, ast.Constant) and n.value == "payload_schema"
        for n in ast.walk(verify)
    ), "cmd_verify must compare payload indexes"


def test_the_config_is_carried_verbatim() -> None:
    """Rebuild from the stored config object, not from a hand-picked field list.

    A distance metric or HNSW parameter silently dropped restores a collection
    that works and answers differently — the failure mode this whole tool is
    built to avoid.
    """
    src = _source()
    assert '"config": info["config"]' in src, (
        "export must store the collection config verbatim as the API returned it"
    )
    assert "not carried over" in src, (
        "import must report config keys it could not forward, so a dropped setting "
        "cannot pass for a clean migration"
    )


def test_import_refuses_to_write_into_a_populated_store() -> None:
    """Importing on top of existing collections would merge, not restore."""
    assert "already exists on the target" in _source(), (
        "import must refuse when the target collection already exists"
    )


def test_unverified_collection_shapes_are_announced() -> None:
    """Named/sparse vectors, quantization, payload indexes: coded, not exercised."""
    src = _source()
    assert "_warn_unverified_features" in src
    for feature in ("sparse_vectors", "quantization_config", "payload_schema"):
        assert feature in src, f"the unverified-feature guard no longer checks {feature}"


def test_the_data_destroying_shortcut_stays_documented_where_operators_look() -> None:
    """The obvious "fix" for the upgrade panic must stay called out in compose.

    Starting 1.19 on a 1.13-era store panics and names a JSON file, so the
    tempting move is to edit ``shard_key_mapping.json`` from ``{}`` to ``[]``.
    That makes Qdrant start, report every collection ``green``, and serve a
    store that has lost 99% of its points — measured, 207,920 → 182,889. An
    operator with a crash-looping production stack will find that shortcut in
    minutes, so the warning has to live next to the pin they are about to change,
    not only in a tool they have not opened yet.
    """
    compose = (REPO_ROOT / "infrastructure" / "docker-compose.yml").read_text()
    assert "shard_key_mapping" in compose, (
        "docker-compose.yml no longer warns against hand-editing "
        "shard_key_mapping.json to get past the upgrade panic"
    )
    assert "qdrant_migrate.py" in compose, (
        "docker-compose.yml must point at the migration tool next to the qdrant pin"
    )


# ---------------------------------------------------------------------------
# Behaviour, not shape: the two functions that decide what a migrated collection
# actually looks like. Everything above reads the source; these run it.
# ---------------------------------------------------------------------------

def _tool() -> Any:
    """Import the migration tool by path — it ships as a script, not a package."""
    spec = importlib.util.spec_from_file_location("qdrant_migrate", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: What the LIVE server returns for this project's own collections. Not invented:
#: read off qdrant 1.19.0 on 2026-08-21 from `architecture`. Both indexes use a
#: non-default tokenizer, which is the whole point.
LIVE_PAYLOAD_SCHEMA = {
    "search_tokens": {
        "data_type": "text",
        "params": {"type": "text", "tokenizer": "whitespace", "min_token_len": 1, "lowercase": True},
        "points": 4768,
    },
    "search_prefixes": {
        "data_type": "text",
        "params": {"type": "text", "tokenizer": "prefix", "min_token_len": 3, "lowercase": True},
        "points": 4768,
    },
}


def test_payload_index_params_survive_the_migration() -> None:
    """A `prefix` index rebuilt with default params answers different queries.

    The tool forwarded only ``data_type`` until 2026-08-21, so every migration of
    this project's own collections silently degraded search while reporting
    success. The dump already held the params; only the import threw them away.
    """
    schema = _tool()._normalized_payload_schema(LIVE_PAYLOAD_SCHEMA)
    assert schema["search_prefixes"] == {
        "type": "text", "tokenizer": "prefix", "min_token_len": 3, "lowercase": True,
    }
    assert schema["search_tokens"]["tokenizer"] == "whitespace"


def test_a_bare_index_type_still_works() -> None:
    """Not every index has params; `keyword` is just a string."""
    assert _tool()._normalized_payload_schema({"kind": {"data_type": "keyword", "points": 7}}) == {
        "kind": "keyword",
    }


def test_the_live_point_count_is_not_part_of_the_comparison() -> None:
    """`points` moves while data is being imported — comparing it would fail every verify."""
    tool = _tool()
    moved = json.loads(json.dumps(LIVE_PAYLOAD_SCHEMA))
    moved["search_tokens"]["points"] = 0
    assert tool._normalized_payload_schema(moved) == tool._normalized_payload_schema(LIVE_PAYLOAD_SCHEMA)


def test_an_index_type_missing_from_params_is_recovered_from_data_type() -> None:
    """`field_schema` needs a `type`; the API is not obliged to repeat it in params."""
    got = _tool()._normalized_payload_schema(
        {"n": {"data_type": "integer", "params": {"lookup": True, "range": False}}}
    )
    assert got["n"] == {"type": "integer", "lookup": True, "range": False}


def test_a_config_field_the_older_target_never_had_is_dropped_and_reported(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Downgrades are a supported direction, and only measurement decides which
    fields a given target knows.

    Qdrant 1.19 has `hnsw_config.memory` and `strict_mode_config.search_max_batchsize`;
    1.17 does not (compared from both versions' openapi.json). Carrying the config
    verbatim is right until the target is older, at which point the whole create is
    rejected and the data stays in the dump. So an unknown field is shed, the create
    retried, and the loss printed — never swallowed.
    """
    tool = _tool()
    seen: list[dict[str, Any]] = []

    def fake_request(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
        assert body is not None
        seen.append(json.loads(json.dumps(body)))
        for field in ("memory", "search_max_batchsize"):
            if field in json.dumps(body):
                raise tool.RequestError(
                    f"PUT {url} -> HTTP 400", 400,
                    '{"status":{"error":"Format error in JSON body: unknown field '
                    f'`{field}`, expected one of `m`, `ef_construct`"}}}}',
                )
        return {}

    tool._request = fake_request
    body = {
        "vectors": {"size": 384, "distance": "Cosine"},
        "hnsw_config": {"m": 16, "memory": {"kind": "low"}},
        "strict_mode_config": {"enabled": False, "search_max_batchsize": 100},
    }
    tool._create_collection("http://q:6333", "architecture", body)

    assert len(seen) == 3, "each unknown field costs exactly one retry"
    assert seen[-1] == {
        "vectors": {"size": 384, "distance": "Cosine"},
        "hnsw_config": {"m": 16},
        "strict_mode_config": {"enabled": False},
    }, "only the rejected fields may be dropped — nothing else"
    err = capsys.readouterr().err
    assert "memory" in err and "search_max_batchsize" in err, (
        "a setting that did not survive the migration must be printed, not swallowed"
    )


def test_a_400_that_is_not_an_unknown_field_is_not_retried() -> None:
    """Otherwise this becomes a loop that strips a body until Qdrant accepts something."""
    tool = _tool()
    calls = 0

    def fake_request(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise tool.RequestError(f"PUT {url} -> HTTP 400", 400,
                                '{"status":{"error":"Wrong input: vector size must be > 0"}}')

    tool._request = fake_request
    with pytest.raises(tool.MigrationError):
        tool._create_collection("http://q:6333", "architecture", {"vectors": {"size": 0}})
    assert calls == 1


def test_a_proven_index_shape_no_longer_warns(capsys: pytest.CaptureFixture[str]) -> None:
    """A warning that fires on every migration is a warning nobody reads.

    `text` payload indexes are what THIS project's collections use, and the round
    trip was measured on them (2026-08-21, 1.19.0 -> 1.17.0, 216,586 points:
    params identical and `search_prefixes ~ "postg"` returning the same 61 points
    on both servers). Announcing them as unverified afterwards would train the
    operator to skip the line that still matters.
    """
    tool = _tool()
    tool._warn_unverified_features("code_elements", {
        "config": {"params": {"vectors": {"size": 384, "distance": "Cosine"}}},
        "payload_schema": LIVE_PAYLOAD_SCHEMA,
    })
    assert capsys.readouterr().out == ""


def test_an_unproven_index_shape_still_warns(capsys: pytest.CaptureFixture[str]) -> None:
    tool = _tool()
    tool._warn_unverified_features("some_collection", {
        "config": {"params": {"vectors": {"size": 384, "distance": "Cosine"}}},
        "payload_schema": {"tenant": {"data_type": "keyword", "points": 3}},
    })
    out = capsys.readouterr().out
    assert "non-text payload indexes" in out and "tenant" in out
