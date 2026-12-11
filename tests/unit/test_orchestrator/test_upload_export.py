"""Tests for upload_export_bundle activity (P0.3.d).

Uploads a canonical JSON bundle to an S3-compatible bucket with
versioning/immutability (knowledge/note/b1f9404e39d64bfab20365ec3b29e08a §8). The activity is part of
ADR-023 durability layer 2 — a failure here is a real backup gap, so
exceptions propagate and Temporal retries. Missing configuration is
treated as misconfiguration (raise) rather than silent no-op: we would
rather notice via alert than discover an empty bucket during disaster
recovery.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from orchestrator_service.activities.upload_export import (
    UploadResult,
    upload_export_bundle,
)

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "a-capability-must-be-reachable-on-the-configuration-the-product-ships",
)


def _patched_client_factory(
    put_object_return: dict | None = None,
    *,
    side_effect: object = None,
):
    client = MagicMock()
    if side_effect is not None:
        client.put_object.side_effect = side_effect
    else:
        client.put_object.return_value = put_object_return or {
            "ETag": '"abc123"',
            "VersionId": "v1",
        }
    factory = MagicMock(return_value=client)
    return (
        patch(
            "orchestrator_service.activities.upload_export._build_s3_client",
            factory,
        ),
        client,
        factory,
    )


class _FakeSettings:
    def __init__(
        self, *, bucket: str, region: str, endpoint_url: str, key_prefix: str,
        local_dir: str = "",
    ) -> None:
        self.apoc_export_bucket = bucket
        self.apoc_export_region = region
        self.apoc_export_endpoint_url = endpoint_url
        self.apoc_export_key_prefix = key_prefix
        self.apoc_export_local_dir = local_dir


def _patch_settings(**overrides: str):
    defaults: dict[str, str] = {
        "bucket": "ai-council-backups",
        "region": "us-east-1",
        "endpoint_url": "",
        "key_prefix": "conventions-knowledge",
        # Empty by default here, so every pre-existing test keeps exercising the S3 path
        # exactly as it did — a fake that silently gained a filesystem fallback would
        # change what those tests mean without changing a line of them.
        "local_dir": "",
    }
    defaults.update(overrides)
    return patch(
        "orchestrator_service.activities.upload_export.settings",
        _FakeSettings(**defaults),
    )


BUNDLE = b'{"format_version":"1.0"}\n'
EXPECTED_SHA8 = hashlib.sha256(BUNDLE).hexdigest()[:8]


@pytest.mark.asyncio
class TestUploadExportBundle:
    async def test_no_destination_at_all_raises(self) -> None:
        """No sink of any kind = misconfiguration, not a silent skip.

        Per ADR-023 layer 2 this is a backup path; a silent no-op would surface only
        during disaster recovery. Raise early so the workflow retry and Temporal alerting
        fire immediately.

        This assertion used to read "empty bucket raises". That contract changed on
        2026-08-23 when the filesystem sink was added: an empty bucket is now a FALLBACK,
        not a misconfiguration, because requiring object storage is what kept this layer
        from ever running on an install with a thousand entries in it. The refusal did not
        go away — it moved to the case that is genuinely unconfigured, no destination at
        all, which `TestFilesystemSink` also pins from the other side.
        """
        with _patch_settings(bucket="", local_dir=""), pytest.raises(
            ValueError, match="no destination at all",
        ):
            await upload_export_bundle(
                project_id="proj-1",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

    async def test_key_format_follows_spec(self) -> None:
        """Key = `{prefix}/{project_id}/{exported_at}-{sha256[:8]}.json`.

        Spec in knowledge/note/b1f9404e39d64bfab20365ec3b29e08a §8 is the contract for DR: keys must be
        reconstructable from Neo4j `audit_log` timestamps + bundle bytes.
        """
        settings_patch = _patch_settings()
        client_patch, client, factory = _patched_client_factory()
        with settings_patch, client_patch:
            result = await upload_export_bundle(
                project_id="2f8a3e1b-0000",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        expected_key = (
            f"conventions-knowledge/2f8a3e1b-0000/"
            f"2026-04-20T13:45:12Z-{EXPECTED_SHA8}.json"
        )
        assert isinstance(result, UploadResult)
        assert result.object_key == expected_key
        assert result.bucket == "ai-council-backups"
        assert result.size_bytes == len(BUNDLE)
        assert result.etag == '"abc123"'
        assert result.version_id == "v1"

        put_kwargs = client.put_object.call_args.kwargs
        assert put_kwargs["Bucket"] == "ai-council-backups"
        assert put_kwargs["Key"] == expected_key
        assert put_kwargs["Body"] == BUNDLE
        assert put_kwargs["ContentType"] == "application/json"
        factory.assert_called_once()

    async def test_custom_key_prefix(self) -> None:
        settings_patch = _patch_settings(key_prefix="custom/backups")
        client_patch, client, _ = _patched_client_factory()
        with settings_patch, client_patch:
            result = await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
        assert result.object_key.startswith("custom/backups/p/")

    async def test_endpoint_url_passed_to_factory(self) -> None:
        """Non-empty endpoint_url routes to an S3-compatible backend
        (MinIO/B2/R2). Empty string means default AWS endpoints.
        """
        settings_patch = _patch_settings(endpoint_url="https://minio.local:9000")
        client_patch, _, factory = _patched_client_factory()
        with settings_patch, client_patch:
            await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
        # Factory receives the region + endpoint so real callers can build a
        # boto3 client with the right signer. Validates the config → client
        # bridge without exercising network.
        call_kwargs = factory.call_args.kwargs
        assert call_kwargs["region_name"] == "us-east-1"
        assert call_kwargs["endpoint_url"] == "https://minio.local:9000"

    async def test_no_endpoint_url_means_default_aws(self) -> None:
        settings_patch = _patch_settings(endpoint_url="")
        client_patch, _, factory = _patched_client_factory()
        with settings_patch, client_patch:
            await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
        # endpoint_url absent → factory must not pass an explicit endpoint so
        # boto3 resolves AWS S3 via region defaults.
        call_kwargs = factory.call_args.kwargs
        assert "endpoint_url" not in call_kwargs or call_kwargs["endpoint_url"] is None

    async def test_upload_failure_propagates(self) -> None:
        """Upload errors are NOT swallowed — Temporal retries the activity.

        Silent-success here would mask a durability regression; compare the
        author-resolver activity (T0.3.c), which DOES swallow because it
        only affects author email resolution, not the backup itself.
        """
        settings_patch = _patch_settings()
        client_patch, _, _ = _patched_client_factory(
            side_effect=ConnectionError("S3 unreachable"),
        )
        with settings_patch, client_patch, pytest.raises(
            ConnectionError, match="S3 unreachable",
        ):
            await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

    async def test_version_id_optional(self) -> None:
        """Non-versioned buckets still allow upload — VersionId may be absent."""
        settings_patch = _patch_settings()
        client_patch, _, _ = _patched_client_factory({"ETag": '"x"'})
        with settings_patch, client_patch:
            result = await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
        assert result.etag == '"x"'
        assert result.version_id == ""


# ---------------------------------------------------------------------------
# The filesystem sink (2026-08-23).
#
# ADR-023 layer 2 was built S3-only. Measured on this install the same day: the bucket
# was unset, so the layer had never run once in four months — a thousand live knowledge
# entries and 59 MUST conventions existing nowhere else, with no copy anywhere. The
# project's own rule is that a capability must be reachable on the configuration the
# product SHIPS, and object storage is not something a fresh install has.
#
# The sink is a fallback, never a preference: a directory on the same host dies with the
# host. It survives the failure that actually occurred here — an upsert replacing a
# 3 726-byte entry with a 97-byte probe, recovered only by luck from a transcript.
#
# Verified non-decorative — the sink was removed and the original
# `if not settings.apoc_export_bucket: raise` restored, then the file re-run:
#
#     4 failed, 8 passed
#       the three sink tests, plus `test_no_destination_at_all_raises` (its refusal
#       message is part of the new contract)
#     the bucket-wins control passed throughout, which is the intended split: it is
#     about precedence, not about the sink existing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFilesystemSink:
    async def test_it_writes_the_bundle_when_no_bucket_is_configured(
        self, tmp_path: Path,
    ) -> None:
        with _patch_settings(bucket="", local_dir=str(tmp_path)):
            result = await upload_export_bundle(
                project_id="p1",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        assert (tmp_path / result.object_key).read_bytes() == BUNDLE
        assert result.size_bytes == len(BUNDLE)
        assert result.bucket.startswith("file://"), (
            "the result must name where the bundle went — a caller reads this field to "
            "find it again, and an empty one says nothing"
        )

    async def test_the_key_layout_matches_the_object_store(self, tmp_path: Path) -> None:
        """Same tree as the S3 keys, so a directory can be synced into a bucket with no
        rename and one set of DR instructions reads correctly for both sinks."""
        with _patch_settings(bucket="", local_dir=str(tmp_path)):
            result = await upload_export_bundle(
                project_id="2f8a3e1b-0000",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        assert result.object_key == (
            f"conventions-knowledge/2f8a3e1b-0000/2026-04-20T13:45:12Z-{EXPECTED_SHA8}.json"
        )

    async def test_no_partial_file_is_left_under_any_name(self, tmp_path: Path) -> None:
        """Write-then-rename, so nothing can read a truncated bundle as the backup.

        The point of this sink is that somebody, at a bad moment, finds that what they
        kept is what they thought.
        """
        with _patch_settings(bucket="", local_dir=str(tmp_path)):
            await upload_export_bundle(
                project_id="p1",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        leftovers = [p.name for p in tmp_path.rglob(".*.partial")]
        assert not leftovers, f"temporary files survived the write: {leftovers}"

    async def test_a_configured_bucket_still_wins(self, tmp_path: Path) -> None:
        """Positive control. Object storage is off-host and a directory is not, so a
        configured bucket must never be quietly downgraded to a local copy — that turns a
        real backup into a false one with nobody told."""
        client_patch, client, _factory = _patched_client_factory()
        with _patch_settings(local_dir=str(tmp_path)), client_patch:
            result = await upload_export_bundle(
                project_id="p1",
                bundle_bytes=BUNDLE,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        assert result.bucket == "ai-council-backups"
        client.put_object.assert_called_once()
        assert not list(tmp_path.rglob("*.json")), "nothing may be written locally"


def test_the_fake_settings_carry_every_field_the_activity_reads() -> None:
    """The fake stands in for the real Settings, so it is checked against them.

    Derived from the REAL settings object, not from a list somebody maintains: an
    `apoc_export_*` field added to production config and forgotten here would make every
    test above run against a stand-in that cannot express the new behaviour — which is
    exactly how the sink could have been added with green tests and no sink.
    """
    from orchestrator_service.config import settings as real

    real_fields = {n for n in vars(real) if n.startswith("apoc_export_")}
    fake_fields = set(vars(_FakeSettings(
        bucket="b", region="r", endpoint_url="", key_prefix="p",
    )))

    missing = sorted(real_fields - fake_fields)
    assert not missing, (
        f"_FakeSettings does not carry {missing}; the activity reads them from the real "
        f"settings and would see an AttributeError, or worse, a stale default"
    )
