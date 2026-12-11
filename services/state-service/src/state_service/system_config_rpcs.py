"""The system_config RPCs: the closed key allowlist, the size cap, encryption at the edge and which
keys may ever return their plaintext (T1.11.a, ADR-024).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DeleteSystemConfigRequest,
    DeleteSystemConfigResponse,
    GetSystemConfigRequest,
    GetSystemConfigResponse,
    ListSystemConfigKeysRequest,
    ListSystemConfigKeysResponse,
    SetSystemConfigRequest,
    SetSystemConfigResponse,
    SystemConfigEntry,
)

from state_service.crypto import SystemConfigCipher
from state_service.models import (
    SystemConfig,
)

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


def _require_supported_system_config_key(key: str) -> None:
    """Reject anything outside ``SUPPORTED_SYSTEM_CONFIG_KEYS`` (T1.11.a).

    The closed allowlist is the public contract; bouncing unknown keys
    here means a buggy admin UI cannot create rows that no consumer
    will ever read.
    """
    if not key:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "key is required",
        )
    if key not in SUPPORTED_SYSTEM_CONFIG_KEYS:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unsupported system_config key: {key!r}",
        )


def _system_config_entry_to_proto(
    row: SystemConfig,
    value: str = "",
) -> SystemConfigEntry:
    """Project a ``SystemConfig`` row to the wire shape.

    ``value`` is passed in already-decrypted by the caller and ONLY for keys
    in :data:`NON_SECRET_SYSTEM_CONFIG_KEYS`; it defaults to empty so every
    other call site stays metadata-only by construction rather than by
    remembering to omit it.
    """
    return SystemConfigEntry(
        key=row.key,
        updated_at=Timestamp(seconds=int(row.updated_at.timestamp())),
        updated_by=row.updated_by or "",
        value=value,
    )


# T1.11.a: closed allowlist for ``system_config`` keys.  Anything outside
# this set is rejected before reaching the DB so a bug in the admin UI
# can't spray garbage rows.  Keep in lock-step with
# ``knowledge/note/22e46db9d2f748d8b6475262d79d8eba`` §P1.11.a.
SUPPORTED_SYSTEM_CONFIG_KEYS: frozenset[str] = frozenset({
    # ADR-041 moved the GitLab OAuth APPLICATION per-user: ``client_id`` and
    # ``client_secret`` live in ``forge_credential`` keyed by (user_id,
    # provider), and migration 038 deleted the deployment-global rows.  They
    # are deliberately absent here — ``ForgeCredentialResolver`` reads them
    # only via ``GetForgeCredential``, so accepting a write would store a
    # value no reader ever consults.  ``_migrate_global_gitlab_creds`` still
    # reads the old rows directly at boot (not through this allowlist) for
    # installations that have not upgraded yet.
    #
    # ``forge.gitlab.base_url`` is gone for the same reason as of migration
    # 044: the instance is issued-WITH the application, so it belongs on the
    # ``forge_credential`` row rather than in a global value an admin could
    # change out from under every user.
    # ``_migrate_global_gitlab_base_url`` reads the old row directly at boot.
    #
    # GitHub stays wholly deployment-level: its model is App installation,
    # not per-user OAuth. The App is its ID and private key; its slug and page
    # are GitHub's to name (``GET /app``), so no slug key exists (migration 069
    # removed the stored ones).
    "forge.github.app_id",
    "forge.github.app_private_key_pem",
    # External analysis-source connections (ADR-040): encrypted JSON
    # {"url", "token", "edition?"}. One key per external provider — moves the
    # connection from the AI_COUNCIL_ANALYSIS_SOURCES env var to a UI-managed,
    # Fernet-encrypted runtime config (mirrors the forge OAuth creds path).
    "analysis_source.sonarqube",
})


# Keys whose plaintext MAY be returned to an authenticated admin's browser.
#
# Fail-closed by construction: membership is opt-in, so a key added to
# SUPPORTED_SYSTEM_CONFIG_KEYS without being classified here stays write-only
# and its value never round-trips. Only put a key here if leaking it to the
# admin who can already overwrite it is harmless — addresses and public
# identifiers, never credentials.
#
# Why show them at all: a write-only field renders as an empty box next to a
# "configured" badge, which reads as "unset" and gives the admin no way to
# check what is actually stored. That is fine for a secret (you rotate it
# blind) and actively misleading for an instance URL.
NON_SECRET_SYSTEM_CONFIG_KEYS: frozenset[str] = frozenset({
    "forge.github.app_id",
})


# Hard cap on plaintext value size.  4 KiB headroom over a typical
# 2 KiB GitHub App PEM private key avoids surprising callers, while
# keeping the wire payload bounded.
MAX_SYSTEM_CONFIG_VALUE_BYTES = 16 * 1024


class SystemConfigRpcs:
    """Get, set, delete and list deployment-wide runtime configuration."""

    _repo: StateRepository
    _system_config_cipher: SystemConfigCipher | None

    async def get_system_config(
        self, get_system_config_request: GetSystemConfigRequest,
    ) -> GetSystemConfigResponse:
        req = get_system_config_request
        _require_supported_system_config_key(req.key)

        row = await self._repo.get_system_config(req.key)
        if row is None:
            return GetSystemConfigResponse(found=False)

        # Row exists but cipher missing → deployment misconfig.
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "system_config encryption keys are not configured "
                    "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        try:
            value = self._system_config_cipher.decrypt(row.value_enc)
        except ValueError as exc:
            # Wrong key, tampered ciphertext, or rotated-out key. Surface
            # as FAILED_PRECONDITION so the operator notices and rolls
            # the right key in rather than getting an opaque 500.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"system_config[{req.key}] decryption failed: {exc}",
            ) from exc

        return GetSystemConfigResponse(
            value=value,
            found=True,
            entry=_system_config_entry_to_proto(row),
        )

    async def set_system_config(
        self, set_system_config_request: SetSystemConfigRequest,
    ) -> SetSystemConfigResponse:
        req = set_system_config_request
        _require_supported_system_config_key(req.key)

        if not req.actor_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "actor_id is required for system_config writes",
            )
        if not req.value:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "value must be non-empty (use DeleteSystemConfig to clear)",
            )
        if len(req.value.encode("utf-8")) > MAX_SYSTEM_CONFIG_VALUE_BYTES:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                (
                    f"value exceeds {MAX_SYSTEM_CONFIG_VALUE_BYTES}-byte cap "
                    f"(got {len(req.value.encode('utf-8'))} bytes)"
                ),
            )
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "system_config encryption keys are not configured "
                    "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        ciphertext = self._system_config_cipher.encrypt(req.value)
        row = await self._repo.set_system_config(
            key=req.key,
            value_enc=ciphertext,
            actor_id=req.actor_id,
        )
        return SetSystemConfigResponse(entry=_system_config_entry_to_proto(row))

    async def delete_system_config(
        self, delete_system_config_request: DeleteSystemConfigRequest,
    ) -> DeleteSystemConfigResponse:
        req = delete_system_config_request
        _require_supported_system_config_key(req.key)
        if not req.actor_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "actor_id is required for system_config writes",
            )
        deleted = await self._repo.delete_system_config(
            req.key, actor_id=req.actor_id,
        )
        return DeleteSystemConfigResponse(deleted=deleted)

    async def list_system_config_keys(
        self,
        list_system_config_keys_request: ListSystemConfigKeysRequest,  # noqa: ARG002 — empty request, kept for proto symmetry
    ) -> ListSystemConfigKeysResponse:
        rows = await self._repo.list_system_config_metadata()
        return ListSystemConfigKeysResponse(
            entries=[
                _system_config_entry_to_proto(r, self._non_secret_value(r))
                for r in rows
            ],
        )

    def _non_secret_value(self, row: SystemConfig) -> str:
        """Decrypted plaintext for a non-secret key, else ``""``.

        A decryption failure here is NOT fatal: the caller is listing which
        keys exist, and one unreadable row (wrong/rotated encryption key)
        must not blank the whole page. The row still reports as configured
        and simply shows no value — the same shape a secret has.
        """
        if row.key not in NON_SECRET_SYSTEM_CONFIG_KEYS:
            return ""
        if self._system_config_cipher is None:
            return ""
        try:
            return self._system_config_cipher.decrypt(row.value_enc)
        except ValueError:
            logger.warning(
                "system_config[%s] could not be decrypted for listing — "
                "reporting it as configured with no value",
                row.key,
                exc_info=True,
            )
            return ""
