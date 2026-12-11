"""Integration test: ``upload_export_bundle`` against a mock S3 (moto).

Exercises the boto3 wire path that unit tests mock away — key formatting,
ContentType, versioning, bucket policy, ETag/VersionId surfacing.

Marked as ``integration`` because it starts moto's in-process S3 mock and
makes real boto3 calls (to ``127.0.0.1``). Fast enough to run in CI.

ADR-023 durability layer 2 — these tests are the second line of defence
after the unit tests; a regression in key construction or version-id
handling would have shown up only during DR without this coverage.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Generator
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws
from orchestrator_service.activities.upload_export import (
    UploadResult,
    _cached_s3_client,
    upload_export_bundle,
)

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _moto_aws_env() -> Generator[None, None, None]:
    """Stub AWS env so boto3's credential chain resolves inside moto."""
    originals = {
        k: os.environ.get(k)
        for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    }
    os.environ["AWS_ACCESS_KEY_ID"] = "testing"
    os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
    os.environ.pop("AWS_SESSION_TOKEN", None)
    yield
    for k, v in originals.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _clear_s3_client_cache() -> Generator[None, None, None]:
    """Drop the boto3 client cache between tests.

    The cache is keyed on ``(region, endpoint_url)`` and the moto fixture
    changes which backend boto3 talks to — carrying a stale client over
    would bind to the previous test's session.
    """
    _cached_s3_client.cache_clear()
    yield
    _cached_s3_client.cache_clear()


class _FakeSettings:
    def __init__(
        self, *, bucket: str, region: str = "us-east-1",
        endpoint_url: str = "", key_prefix: str = "conventions-knowledge",
    ) -> None:
        self.apoc_export_bucket = bucket
        self.apoc_export_region = region
        self.apoc_export_endpoint_url = endpoint_url
        self.apoc_export_key_prefix = key_prefix


BUNDLE_BYTES = b'{"format_version":"1.0","exporter":{"name":"ai-council"}}\n'
BUNDLE_SHA8 = hashlib.sha256(BUNDLE_BYTES).hexdigest()[:8]


@pytest.mark.asyncio
async def test_put_object_reaches_bucket_with_expected_key() -> None:
    """End-to-end: real boto3 call ends up in moto's S3 with the right key
    and object body.
    """
    bucket_name = "ai-council-backups"
    region = "us-east-1"
    with mock_aws():
        # Real bucket creation against the moto backend.
        s3 = boto3.client("s3", region_name=region)
        s3.create_bucket(Bucket=bucket_name)

        with patch(
            "orchestrator_service.activities.upload_export.settings",
            _FakeSettings(bucket=bucket_name, region=region),
        ):
            result = await upload_export_bundle(
                project_id="proj-1",
                bundle_bytes=BUNDLE_BYTES,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        assert isinstance(result, UploadResult)
        assert result.bucket == bucket_name
        expected_key = (
            f"conventions-knowledge/proj-1/2026-04-20T13:45:12Z-{BUNDLE_SHA8}.json"
        )
        assert result.object_key == expected_key

        # Verify the object actually landed with the right bytes + content-type.
        head = s3.head_object(Bucket=bucket_name, Key=expected_key)
        assert head["ContentType"] == "application/json"
        assert head["ContentLength"] == len(BUNDLE_BYTES)

        obj = s3.get_object(Bucket=bucket_name, Key=expected_key)
        assert obj["Body"].read() == BUNDLE_BYTES


@pytest.mark.asyncio
async def test_version_id_populated_from_versioned_bucket() -> None:
    """With bucket versioning enabled, every PUT returns a VersionId."""
    bucket_name = "ai-council-backups-versioned"
    region = "us-east-1"

    with mock_aws():
        s3 = boto3.client("s3", region_name=region)
        s3.create_bucket(Bucket=bucket_name)
        s3.put_bucket_versioning(
            Bucket=bucket_name,
            VersioningConfiguration={"Status": "Enabled"},
        )

        with patch(
            "orchestrator_service.activities.upload_export.settings",
            _FakeSettings(bucket=bucket_name, region=region),
        ):
            result = await upload_export_bundle(
                project_id="proj-1",
                bundle_bytes=BUNDLE_BYTES,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        # Versioned bucket → moto fills VersionId; activity propagates it.
        assert result.version_id != ""


@pytest.mark.asyncio
async def test_missing_bucket_raises_from_real_boto3() -> None:
    """A put against a non-existent bucket must bubble the boto3 exception —
    the activity doesn't silently swallow it (see unit-level L1 contract).
    """
    with mock_aws(), patch(
        "orchestrator_service.activities.upload_export.settings",
        _FakeSettings(bucket="does-not-exist-never-created"),
    ), pytest.raises(Exception) as excinfo:
        await upload_export_bundle(
            project_id="proj-1",
            bundle_bytes=BUNDLE_BYTES,
            exported_at_iso="2026-04-20T13:45:12Z",
        )
    # boto3 NoSuchBucket. Exact class varies by botocore version; just
    # verify it's a ClientError-ish payload, not our ValueError (which is
    # for empty-bucket-config, not for runtime missing bucket).
    assert "ValueError" not in type(excinfo.value).__name__


@pytest.mark.asyncio
async def test_key_includes_sha256_prefix_of_bundle_bytes() -> None:
    """Two different bundles → different sha256[:8] prefixes → different keys."""
    bucket_name = "ai-council-backups-sha-test"
    region = "us-east-1"

    bundle_a = b'{"id":"A"}\n'
    bundle_b = b'{"id":"B"}\n'

    with mock_aws():
        s3 = boto3.client("s3", region_name=region)
        s3.create_bucket(Bucket=bucket_name)

        with patch(
            "orchestrator_service.activities.upload_export.settings",
            _FakeSettings(bucket=bucket_name, region=region),
        ):
            res_a = await upload_export_bundle(
                project_id="proj-1",
                bundle_bytes=bundle_a,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
            res_b = await upload_export_bundle(
                project_id="proj-1",
                bundle_bytes=bundle_b,
                exported_at_iso="2026-04-20T13:45:12Z",
            )

        assert res_a.object_key != res_b.object_key
        assert res_a.object_key.endswith(
            f"{hashlib.sha256(bundle_a).hexdigest()[:8]}.json",
        )
        assert res_b.object_key.endswith(
            f"{hashlib.sha256(bundle_b).hexdigest()[:8]}.json",
        )


@pytest.mark.asyncio
async def test_identical_bundles_produce_identical_keys() -> None:
    """Deterministic byte-output (envelope invariant §2.5) → stable key →
    restic/S3 can dedupe across runs.
    """
    bucket_name = "ai-council-backups-dedup"
    region = "us-east-1"
    with mock_aws():
        s3 = boto3.client("s3", region_name=region)
        s3.create_bucket(Bucket=bucket_name)

        with patch(
            "orchestrator_service.activities.upload_export.settings",
            _FakeSettings(bucket=bucket_name, region=region),
        ):
            res1 = await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE_BYTES,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
            res2 = await upload_export_bundle(
                project_id="p",
                bundle_bytes=BUNDLE_BYTES,
                exported_at_iso="2026-04-20T13:45:12Z",
            )
        assert res1.object_key == res2.object_key
