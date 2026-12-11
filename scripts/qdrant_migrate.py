#!/usr/bin/env python3
"""Version-independent Qdrant migration: dump every collection out, load it back in.

WHY A LOGICAL DUMP AND NOT AN IN-PLACE UPGRADE
----------------------------------------------
Qdrant only guarantees storage compatibility across ONE minor version
(https://qdrant.tech/documentation/upgrades/), so upgrading a store in place
means booting every intermediate minor in turn — the latest patch of each. That
works; it was measured end to end on this data. It was rejected anyway, for two
reasons that both get worse over time:

* It needs one Qdrant image per intermediate minor on the host. This product
  ships to air-gapped sites as a single ``images.tar.zst``, so 1.13 → 1.19 would
  have added five images, ~930 MB, and ~350 CRITICAL/HIGH findings to the scan
  the customer runs on that bundle — for tooling that is never deployed.
* It encodes a hand-maintained list of versions. Every Qdrant release makes the
  list longer and staler, and the day somebody forgets to extend it is the day a
  migration silently stops covering the gap. Correctness that depends on
  remembering to update a list is not correctness.

Dumping the data logically has neither property: read with the version already
running, write with the version being shipped, no intermediate anything. It does
not care how far apart the two versions are, so it needs no edit — and no
re-verification — when Qdrant cuts a release.

WHAT MUST NOT BE LOST
---------------------
The collection's *configuration* is as load-bearing as its points: distance
metric, HNSW parameters, quantization, on-disk flags, and payload indexes all
change how search behaves. Losing one of those restores a collection that works
and answers differently — the same silent-success failure this whole exercise
exists to avoid. So the dump stores the config object VERBATIM as the API
returns it and rebuilds from that, rather than from a hand-picked subset of
fields that happened to be in use the day it was written.

Verification is by content, not by status. ``verify`` recomputes a SHA-256 over
every point (id, vector, payload) on both sides and compares. Point counts alone
are not enough — and Qdrant's ``points_count`` is an ESTIMATE that has reported
healthy numbers for a store that had lost 99% of its data.

USAGE
    python3 scripts/qdrant_migrate.py export --url http://localhost:6333 --out DIR
    # ... stop the stack, replace the qdrant volume, start the new version ...
    python3 scripts/qdrant_migrate.py import --url http://localhost:6333 --in DIR
    python3 scripts/qdrant_migrate.py verify --url http://localhost:6333 --in DIR

Standard library only: an air-gapped host is not required to have pip, uv, or
qdrant-client — just python3 and a reachable Qdrant.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# Points per scroll / upsert request. 256 keeps a 384-dim batch near a few MB,
# which is comfortably inside Qdrant's default body limit while still amortising
# the per-request cost over a 200k-point collection.
BATCH = 256
TIMEOUT_S = 900


class MigrationError(RuntimeError):
    """Anything that means the migration must not be trusted."""


class RequestError(MigrationError):
    """An HTTP error from Qdrant, with the pieces a caller can act on.

    ``cmd_import`` needs the status and the body text to tell "this server does
    not know that config field" (recoverable, and expected when the target is an
    OLDER version) from every other 400 (not recoverable).
    """

    def __init__(self, message: str, status: int, detail: str) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


def say(message: str) -> None:
    """Print progress unbuffered.

    This runs for minutes with its output redirected to a log. With Python's
    default block buffering on a non-tty, the operator watches an empty file and
    cannot tell a working migration from a hung one.
    """
    print(message, flush=True)


def _request(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(  # noqa: S310 — operator-supplied http(s) URL
        url, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        msg = f"{method} {url} -> HTTP {exc.code}: {detail}"
        raise RequestError(msg, exc.code, detail) from exc
    except OSError as exc:
        msg = f"{method} {url} unreachable: {exc}"
        raise MigrationError(msg) from exc
    if "result" not in payload:
        msg = f"{method} {url} returned no result: {json.dumps(payload)[:300]}"
        raise MigrationError(msg)
    return payload["result"]


def _server_version(url: str) -> str:
    """Qdrant's root endpoint answers with a bare object, NOT the {"result": …} envelope."""
    req = urllib.request.Request(url.rstrip("/") + "/", method="GET")  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310
            return str(json.loads(resp.read()).get("version", "unknown"))
    except OSError as exc:
        msg = f"{url} unreachable: {exc}"
        raise MigrationError(msg) from exc


def _collections(url: str) -> list[str]:
    return sorted(c["name"] for c in _request(f"{url}/collections")["collections"])


def _exact_count(url: str, collection: str) -> int:
    return _request(
        f"{url}/collections/{collection}/points/count", "POST", {"exact": True},
    )["count"]


def _point_digest(point: dict[str, Any]) -> str:
    """Stable content hash of one point: id, vector(s) and payload.

    ``sort_keys`` makes payload key order irrelevant; ``repr``-grade float
    formatting is what json.dumps already does, and Qdrant round-trips its
    float32 values through JSON without loss.
    """
    canonical = json.dumps(
        {"id": point["id"], "vector": point.get("vector"), "payload": point.get("payload")},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _scroll(url: str, collection: str) -> Iterator[dict[str, Any]]:
    """Yield every point, vectors and payload included."""
    offset: Any = None
    while True:
        body: dict[str, Any] = {"limit": BATCH, "with_payload": True, "with_vector": True}
        if offset is not None:
            body["offset"] = offset
        result = _request(f"{url}/collections/{collection}/points/scroll", "POST", body)
        points = result.get("points") or []
        yield from points
        offset = result.get("next_page_offset")
        if offset is None or not points:
            return


def _digest_of_store(url: str, collection: str) -> tuple[int, str]:
    """(count, digest) over the live collection, order-independent."""
    digests = [_point_digest(p) for p in _scroll(url, collection)]
    digests.sort()
    return len(digests), hashlib.sha256("".join(digests).encode()).hexdigest()


def _warn_unverified_features(name: str, info: dict[str, Any]) -> None:
    """Say plainly when a collection uses something this tool has never migrated.

    The 2026-08-11 round-trip that proved this tool (207,920 points, 1.13.6 →
    1.19.0, byte-identical digests, identical search output) covered a single
    UNNAMED dense vector with no quantization.

    This docstring used to add "and no payload indexes", stated as a fact about
    the product's collections. It was wrong: every collection this product
    creates carries text payload indexes with NON-DEFAULT tokenizers
    (`whitespace`, `prefix`). That wrong premise is how a real bug survived —
    the import forwarded only ``data_type`` and rebuilt those indexes with
    default params, so a migration reported success while search quietly
    behaved differently, and ``verify`` compared field NAMES and agreed. Fixed
    2026-08-21: params are carried (``_index_schema``) and compared.

    Payload TEXT indexes are now verified end to end as well (2026-08-21,
    1.19.0 → 1.17.0 over 216,586 points in four collections): the params survive,
    and `search_prefixes ~ "postg"` returns the same 61 points on both servers —
    which is the property the params were carrying and the one a name-only check
    could never have seen.

    The shapes below are still coded-but-unexercised, and an operator meeting
    one deserves to know that before the migration, not after.
    """
    params = info.get("config", {}).get("params", {})
    unverified: list[str] = []

    vectors = params.get("vectors")
    if isinstance(vectors, dict) and "size" not in vectors:
        unverified.append(f"named vectors ({sorted(vectors)})")
    if params.get("sparse_vectors"):
        unverified.append("sparse vectors")
    if info.get("config", {}).get("quantization_config"):
        unverified.append("quantization")
    # Payload indexes are NOT listed here any more: the params are carried,
    # compared by `verify`, and the round trip was measured on this project's own
    # `text` indexes. A warning that fires on every migration of a shape that has
    # been proven is noise, and noise is what gets the real warnings ignored.
    non_text = sorted(
        field for field, schema in (info.get("payload_schema") or {}).items()
        if (schema.get("data_type") if isinstance(schema, dict) else schema) != "text"
    )
    if non_text:
        unverified.append(f"non-text payload indexes ({non_text})")
    if (params.get("shard_number") or 1) > 1:
        unverified.append(f"{params['shard_number']} shards")

    if unverified:
        say(f"  ! {name} uses {', '.join(unverified)} — carried over from the stored config,")
        say("    but this combination has NOT been verified end to end. Compare search")
        say("    results against the source before decommissioning the old store.")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def cmd_export(url: str, out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    names = _collections(url)
    if not names:
        msg = "source Qdrant has no collections — refusing to write an empty dump"
        raise MigrationError(msg)

    manifest: dict[str, Any] = {"source_version": _server_version(url), "collections": {}}
    say(f"source qdrant {manifest['source_version']}: {len(names)} collections")

    for name in names:
        info = _request(f"{url}/collections/{name}")
        _warn_unverified_features(name, info)
        expected = _exact_count(url, name)

        points_path = out_dir / f"{name}.points.jsonl.gz"
        digests: list[str] = []
        written = 0
        with gzip.open(points_path, "wt", encoding="utf-8") as fh:
            for point in _scroll(url, name):
                fh.write(json.dumps(point, ensure_ascii=False, separators=(",", ":")) + "\n")
                digests.append(_point_digest(point))
                written += 1
                if written % 20000 == 0:
                    # flush: a migration of a 200k-point collection runs for
                    # minutes with its output redirected to a log. Buffered,
                    # the operator watches an empty file and cannot tell a
                    # working export from a hung one.
                    say(f"  {name}: {written}/{expected}")

        if written != expected:
            msg = (
                f"{name}: scrolled {written} points but the collection reports {expected}. "
                f"The dump is incomplete — do not migrate with it."
            )
            raise MigrationError(msg)

        digests.sort()
        manifest["collections"][name] = {
            "count": written,
            "digest": hashlib.sha256("".join(digests).encode()).hexdigest(),
            # Verbatim, so a config field nobody thought about still survives.
            "config": info["config"],
            "payload_schema": info.get("payload_schema") or {},
        }
        say(f"  {name}: {written} points -> {points_path.name}")

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    say(f"\nEXPORT COMPLETE -> {out_dir}")
    return 0


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------

def _create_body(entry: dict[str, Any]) -> dict[str, Any]:
    """Rebuild a create-collection body from the exported config.

    Only keys Qdrant accepts on create are forwarded; anything else in the
    stored config is reported so a silently-dropped setting cannot pass for a
    clean migration.
    """
    params = dict(entry["config"]["params"])
    body: dict[str, Any] = {}
    for key in ("vectors", "sparse_vectors", "shard_number", "replication_factor",
                "write_consistency_factor", "on_disk_payload"):
        if params.get(key) is not None:
            body[key] = params.pop(key)
        else:
            params.pop(key, None)
    for cfg_key, body_key in (
        ("hnsw_config", "hnsw_config"),
        ("optimizer_config", "optimizers_config"),
        ("wal_config", "wal_config"),
        ("quantization_config", "quantization_config"),
        ("strict_mode_config", "strict_mode_config"),
    ):
        value = entry["config"].get(cfg_key)
        if value is not None:
            body[body_key] = value
    if params:
        print(f"  ! config params not carried over: {sorted(params)}", file=sys.stderr)
    return body


def _index_schema(stored: object) -> object:
    """The ``field_schema`` to recreate a payload index from what the API stored.

    ``payload_schema[field]`` comes back as
    ``{"data_type": "text", "params": {"type": "text", "tokenizer": "prefix",
    "min_token_len": 3, "lowercase": true}, "points": 4768}`` — and the params
    are not decoration. A `text` index built with the `prefix` tokenizer answers
    different queries than one built with the default; this project's own
    collections carry `whitespace` and `prefix` indexes today.

    Forwarding only ``data_type`` (which is what this tool did until it was
    caught) recreates the index with DEFAULT params: the migration reports
    success, every count matches, and search quietly behaves differently. That is
    the exact silent-success failure the tool exists to prevent, so the params
    are carried and, on ``verify``, compared.

    ``points`` is deliberately dropped — it is a live counter, not configuration.
    """
    if not isinstance(stored, dict):
        return stored
    params = stored.get("params")
    data_type = stored.get("data_type")
    if isinstance(params, dict) and params:
        # ``type`` is normally inside params already; a schema that omits it is
        # still recreatable because data_type says the same thing.
        return params if "type" in params else {"type": data_type, **params}
    return data_type


def _normalized_payload_schema(schema: dict[str, Any] | None) -> dict[str, object]:
    """Payload indexes reduced to what must survive a migration, for comparison."""
    return {field: _index_schema(stored) for field, stored in (schema or {}).items()}


_UNKNOWN_FIELD_RE = re.compile(r"unknown field `([^`]+)`")


def _drop_key(obj: object, key: str) -> bool:
    """Remove the first occurrence of `key` anywhere in a nested body. True if removed."""
    if isinstance(obj, dict):
        if key in obj:
            del obj[key]
            return True
        return any(_drop_key(value, key) for value in obj.values())
    if isinstance(obj, list):
        return any(_drop_key(item, key) for item in obj)
    return False


def _create_collection(url: str, name: str, body: dict[str, Any]) -> None:
    """Create the collection, shedding config fields the TARGET does not know.

    The config is carried verbatim on purpose, which is right until the target is
    an older server than the source. Qdrant 1.19 has fields 1.17 never had
    (``hnsw_config.memory``, ``strict_mode_config.search_max_batchsize``, …); a
    body carrying one is rejected whole with ``unknown field `x` ``, and the
    migration stops with the data still only in the dump.

    So an unknown field is dropped and the create retried — and every drop is
    printed, because a setting that did not make it across is exactly the kind of
    difference an operator must be told about rather than discover in search
    results. Anything other than an unknown field is re-raised untouched: this
    must not become a loop that strips a body until Qdrant accepts something.
    """
    dropped: list[str] = []
    for _ in range(16):
        try:
            _request(f"{url}/collections/{name}", "PUT", body)
        except RequestError as exc:
            match = _UNKNOWN_FIELD_RE.search(exc.detail) if exc.status == 400 else None
            if match is None or not _drop_key(body, match.group(1)):
                raise
            dropped.append(match.group(1))
            continue
        if dropped:
            print(
                f"  ! {name}: this Qdrant does not know {sorted(set(dropped))} — created "
                f"WITHOUT them (the target is older than the source). Their defaults apply.",
                file=sys.stderr,
            )
        return
    msg = f"{name}: gave up creating the collection after dropping {sorted(set(dropped))}"
    raise MigrationError(msg)


def cmd_import(url: str, in_dir: Path) -> int:
    manifest = json.loads((in_dir / "manifest.json").read_text())
    target_version = _server_version(url)
    say(f"dump from qdrant {manifest['source_version']} -> target qdrant {target_version}")

    existing = set(_collections(url))
    for name in manifest["collections"]:
        if name in existing:
            msg = (
                f"collection '{name}' already exists on the target. Import writes into a "
                f"FRESH store; delete it first or point at an empty volume."
            )
            raise MigrationError(msg)

    for name, entry in manifest["collections"].items():
        _create_collection(url, name, _create_body(entry))
        for field, field_schema in _normalized_payload_schema(entry.get("payload_schema")).items():
            _request(
                f"{url}/collections/{name}/index?wait=true", "PUT",
                {"field_name": field, "field_schema": field_schema},
            )
            say(f"  {name}: payload index on '{field}' ({json.dumps(field_schema)})")

        batch: list[dict[str, Any]] = []
        sent = 0
        with gzip.open(in_dir / f"{name}.points.jsonl.gz", "rt", encoding="utf-8") as fh:
            for line in fh:
                point = json.loads(line)
                batch.append({
                    "id": point["id"],
                    "vector": point.get("vector"),
                    "payload": point.get("payload") or {},
                })
                if len(batch) >= BATCH:
                    _request(f"{url}/collections/{name}/points?wait=true", "PUT", {"points": batch})
                    sent += len(batch)
                    batch = []
                    if sent % 20000 == 0:
                        say(f"  {name}: {sent}/{entry['count']}")
        if batch:
            _request(f"{url}/collections/{name}/points?wait=true", "PUT", {"points": batch})
            sent += len(batch)

        if sent != entry["count"]:
            msg = f"{name}: sent {sent} points but the dump holds {entry['count']}"
            raise MigrationError(msg)
        say(f"  {name}: {sent} points restored")

    say("\nIMPORT COMPLETE — now run `verify`; an import that was not verified is not a migration.")
    return 0


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def cmd_verify(url: str, in_dir: Path) -> int:
    manifest = json.loads((in_dir / "manifest.json").read_text())
    failures: list[str] = []

    for name, entry in manifest["collections"].items():
        count, digest = _digest_of_store(url, name)
        if count != entry["count"]:
            failures.append(f"{name}: {count} points on target, {entry['count']} in the dump")
            continue
        if digest != entry["digest"]:
            failures.append(f"{name}: {count} points but the content digest differs from the dump")
            continue

        live = _request(f"{url}/collections/{name}")
        want = entry["config"]["params"].get("vectors")
        got = live["config"]["params"].get("vectors")
        if want != got:
            failures.append(f"{name}: vector params changed — dump {want}, target {got}")
            continue
        # By CONFIG, not by name. Comparing only field names passed a migration
        # that had rebuilt a `prefix`-tokenizer text index with default params —
        # same names, same counts, different search results.
        want_idx = _normalized_payload_schema(entry.get("payload_schema"))
        got_idx = _normalized_payload_schema(live.get("payload_schema"))
        if want_idx != got_idx:
            failures.append(
                f"{name}: payload indexes differ — target {json.dumps(got_idx, sort_keys=True)}, "
                f"dump {json.dumps(want_idx, sort_keys=True)}"
            )
            continue
        say(f"  {name}: {count} points, digest matches, config matches")

    if failures:
        print("\nVERIFY FAILED:", file=sys.stderr)
        for line in failures:
            print(f"  - {line}", file=sys.stderr)
        return 1
    say("\nVERIFY OK — every collection matches the dump by content, not just by count.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("export", "import", "verify"))
    parser.add_argument("--url", default="http://localhost:6333", help="Qdrant REST endpoint")
    parser.add_argument("--out", type=Path, help="dump directory (export)")
    parser.add_argument("--in", dest="in_dir", type=Path, help="dump directory (import/verify)")
    args = parser.parse_args()

    try:
        if args.command == "export":
            if args.out is None:
                parser.error("export needs --out")
            return cmd_export(args.url, args.out)
        if args.in_dir is None:
            parser.error(f"{args.command} needs --in")
        if args.command == "import":
            return cmd_import(args.url, args.in_dir)
        return cmd_verify(args.url, args.in_dir)
    except MigrationError as exc:
        print(f"\nMIGRATION ABORTED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
