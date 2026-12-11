"""Temporal activity: upload APOC export bundle to S3-compatible storage (P0.3.d).

Final step of ADR-023 durability layer 2. Takes the canonical v1.0 bundle
bytes produced by ``build_export_envelope`` (T0.3.a) and persists them to
a versioned object-storage bucket under the key layout mandated by
``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a §8``::

    {prefix}/{project_id}/{exported_at_iso}-{sha256[:8]}.json

Design notes
------------

* **Failures propagate.** Unlike the author resolver (T0.3.c), this is the
  backup path itself. A silent no-op would surface only during disaster
  recovery (sev-1); Temporal retries + its alert pipeline are the right
  failure mode here.
* **Empty ``apoc_export_bucket`` raises.** The setting defaults to ``""``
  so that an unconfigured dev box isn't tempted to make network calls to
  a phantom bucket, but the activity itself refuses to run with no target.
  DR deploys fail loudly, not silently.
* **boto3 sync client under ``asyncio.to_thread``.** Keeps the activity
  coroutine, avoids the aioboto3 dependency, and matches the sync
  character of the existing restic-based backup script.
* **Credentials via env.** ``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY``
  (or IAM) stay the single source of truth — we do not duplicate them in
  ``AI_COUNCIL_*`` variables just to re-thread them through boto3.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UploadResult:
    """Outcome of a single APOC bundle upload."""

    object_key: str
    bucket: str
    etag: str
    version_id: str
    size_bytes: int


@functools.lru_cache(maxsize=8)
def _cached_s3_client(region_name: str, endpoint_url: str | None) -> Any:  # noqa: ANN401
    """Per-(region, endpoint) boto3 client cache.

    boto3 clients are thread-safe and moderately expensive to construct
    (credential provider chain, session init, TLS cache). The APOC export
    workflow fires once per mutation burst plus its retry budget, so an
    uncached client was paying the boot cost 5× against a flaky S3. The
    cache is keyed by the only config that legitimately changes across
    deployments; different buckets are handled via ``Bucket=`` on the
    ``put_object`` call itself, not on the client.
    """
    kwargs: dict[str, Any] = {"region_name": region_name}
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    return boto3.client("s3", **kwargs)


def _build_s3_client(**kwargs: Any) -> Any:  # noqa: ANN401 — boto3 client is dynamically typed
    """Factory indirection so tests can patch the client without touching boto3.

    Routes to the cached client; tests patch THIS function name, not
    ``boto3.client``, so the cache never pollutes test runs.
    """
    return _cached_s3_client(
        region_name=kwargs.get("region_name", "us-east-1"),
        endpoint_url=kwargs.get("endpoint_url") or None,
    )


async def _write_local(object_key: str, bundle_bytes: bytes) -> UploadResult:
    """Write the bundle to the filesystem sink, under the same key layout as S3.

    Same layout on purpose: a directory tree that mirrors the object keys can be synced
    into a bucket later with no rename, and disaster-recovery instructions written for one
    sink read correctly for the other.

    Written to a temporary file and renamed, because `rename` within a filesystem is
    atomic: a reader — a human with `ls`, or a future restore — never sees a half-written
    bundle and mistakes a truncated file for the backup it needs. The failure this whole
    sink exists to survive is somebody discovering, at the worst moment, that what they
    kept was not what they thought.

    Failures propagate, exactly as they do for S3. This IS the backup path; a sink that
    swallows its own errors is worse than no sink, because it also removes the alarm.
    """
    path = Path(settings.apoc_export_local_dir) / object_key
    await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)

    def _atomic_write() -> None:
        tmp = path.with_name(f".{path.name}.partial")
        tmp.write_bytes(bundle_bytes)
        tmp.replace(path)

    await asyncio.to_thread(_atomic_write)

    result = UploadResult(
        object_key=object_key,
        # `bucket` names the destination, whatever kind it is — the field is what a reader
        # of the workflow result uses to find the bundle again, and "" would say nothing.
        bucket=f"file://{settings.apoc_export_local_dir}",
        etag="",
        version_id="",
        size_bytes=len(bundle_bytes),
    )
    logger.info(
        "APOC bundle written to the filesystem sink: path=%s size=%d "
        "(no bucket configured; this copy does NOT survive loss of the host)",
        path,
        result.size_bytes,
    )
    return result


@activity.defn
async def upload_export_bundle(
    project_id: str,
    bundle_bytes: bytes,
    exported_at_iso: str,
) -> UploadResult:
    """Upload a canonical v1.0 bundle to the configured object storage: see :func:`put_bundle`."""
    return await put_bundle(project_id, bundle_bytes, exported_at_iso)


async def put_bundle(project_id: str, bundle_bytes: bytes, exported_at_iso: str) -> UploadResult:
    """Write a canonical v1.0 bundle to the configured object storage, or the filesystem sink.

    ``exported_at_iso`` must already match the envelope's ``exported_at``
    (``YYYY-MM-DDTHH:MM:SSZ``) so key regeneration during DR is trivial.
    """
    sha256_prefix = hashlib.sha256(bundle_bytes).hexdigest()[:8]
    object_key = (
        f"{settings.apoc_export_key_prefix}/{project_id}/"
        f"{exported_at_iso}-{sha256_prefix}.json"
    )

    # A bucket wins whenever one is configured: object storage is off-host, which the
    # filesystem sink is not. The local directory is the FALLBACK, not the preference.
    if not settings.apoc_export_bucket:
        if not settings.apoc_export_local_dir:
            raise ValueError(
                "neither apoc_export_bucket nor apoc_export_local_dir is set — refusing "
                "to run a backup with no destination at all. Set "
                "AI_COUNCIL_APOC_EXPORT_BUCKET for off-host storage, or "
                "AI_COUNCIL_APOC_EXPORT_LOCAL_DIR for a copy beside the database.",
            )
        return await _write_local(object_key, bundle_bytes)

    return await _put_s3(object_key, bundle_bytes)


async def _put_s3(object_key: str, bundle_bytes: bytes) -> UploadResult:
    """Write the bundle to the configured bucket; errors propagate — this IS the backup path."""
    client_kwargs: dict[str, Any] = {"region_name": settings.apoc_export_region}
    if settings.apoc_export_endpoint_url:
        client_kwargs["endpoint_url"] = settings.apoc_export_endpoint_url

    client = _build_s3_client(**client_kwargs)

    response = await asyncio.to_thread(
        client.put_object,
        Bucket=settings.apoc_export_bucket,
        Key=object_key,
        Body=bundle_bytes,
        ContentType="application/json",
    )

    result = UploadResult(
        object_key=object_key,
        bucket=settings.apoc_export_bucket,
        etag=response.get("ETag", ""),
        version_id=response.get("VersionId", ""),
        size_bytes=len(bundle_bytes),
    )
    logger.info(
        "APOC bundle uploaded: bucket=%s key=%s size=%d version_id=%s",
        result.bucket,
        result.object_key,
        result.size_bytes,
        result.version_id or "-",
    )
    return result
