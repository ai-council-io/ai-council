"""A project's deployment secrets and the bundle the workspace worker reads."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    DeleteProjectDeploymentSecretRequest,
    DeleteProjectDeploymentSecretResponse,
    DeploymentSecret,
    GetProjectDeploymentBundleRequest,
    GetProjectDeploymentBundleResponse,
    ListProjectDeploymentSecretsRequest,
    ListProjectDeploymentSecretsResponse,
    UpsertProjectDeploymentSecretRequest,
    UpsertProjectDeploymentSecretResponse,
)

from state_service.crypto import SystemConfigCipher

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


class DeploymentSecretRpcs:
    """The deployment-secret RPCs and ``GetProjectDeploymentBundle``."""

    _repo: StateRepository
    _system_config_cipher: SystemConfigCipher | None

    _DEPLOYMENT_SECRET_KINDS = ("file", "variable")

    def _require_deployment_cipher(self) -> SystemConfigCipher:
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "deployment-secret encryption keys are not configured "
                    "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )
        return self._system_config_cipher

    async def list_project_deployment_secrets(
        self,
        list_project_deployment_secrets_request: ListProjectDeploymentSecretsRequest,
    ) -> ListProjectDeploymentSecretsResponse:
        """Metadata for the settings UI. Values are NEVER included here.

        The value-bearing read is a separate RPC
        (:meth:`get_project_deployment_bundle`) precisely so a user-facing route
        cannot leak one by passing a flag wrongly — there is no flag.
        """
        req = list_project_deployment_secrets_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        rows = await self._repo.list_project_deployment_secrets(req.project_id)
        return ListProjectDeploymentSecretsResponse(
            secrets=[
                DeploymentSecret(
                    kind=r.kind,
                    name=r.name,
                    target_path=r.target_path,
                    description=r.description,
                    # value deliberately omitted
                )
                for r in rows
            ],
        )

    async def get_project_deployment_bundle(
        self,
        get_project_deployment_bundle_request: GetProjectDeploymentBundleRequest,
    ) -> GetProjectDeploymentBundleResponse:
        """Manifest + secret VALUES, for provisioning a task stand.

        Callers materialise these onto disk / into the environment and must
        never hand them back to a model. Secrets are returned unconditionally:
        someone who saved a licence key in the deployment section has already
        stated the intent, and gating on a non-empty manifest would make a
        deliberately-saved secret vanish for a reason nothing on screen explains.
        """
        req = get_project_deployment_bundle_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        cipher = self._require_deployment_cipher()
        project = await self._repo.get_project(req.project_id)
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"Project not found: {req.project_id}",
            )
        manifest = str((project.settings or {}).get("deployment_manifest", "") or "")
        rows = await self._repo.list_project_deployment_secrets(req.project_id)
        secrets: list[DeploymentSecret] = []
        for r in rows:
            try:
                value = cipher.decrypt(r.value_enc)
            except Exception as exc:  # noqa: BLE001 — one bad row must not blind the rest
                logger.warning(
                    "deployment secret %s/%s could not be decrypted (key rotated "
                    "without re-encrypting?); skipping it",
                    r.kind, r.name, exc_info=exc,
                )
                continue
            secrets.append(DeploymentSecret(
                kind=r.kind,
                name=r.name,
                target_path=r.target_path,
                description=r.description,
                value=value,
            ))
        return GetProjectDeploymentBundleResponse(manifest=manifest, secrets=secrets)

    async def upsert_project_deployment_secret(
        self,
        upsert_project_deployment_secret_request: UpsertProjectDeploymentSecretRequest,
    ) -> UpsertProjectDeploymentSecretResponse:
        """Create or update one deployment secret.

        ``value_unchanged`` updates only the metadata — the path an agent has
        just PROVED by running the project, recorded without it ever holding the
        value. On a create it is refused: storing an empty secret that looks real
        is worse than refusing.
        """
        req = upsert_project_deployment_secret_request
        if not req.project_id or not req.name:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id and name are required",
            )
        if req.kind not in self._DEPLOYMENT_SECRET_KINDS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"kind must be one of {self._DEPLOYMENT_SECRET_KINDS}, got {req.kind!r}",
            )
        value_enc: bytes | None = None
        if req.value_unchanged:
            if req.value:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "value_unchanged cannot be combined with a value",
                )
        else:
            if not req.value:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "value is required (or set value_unchanged for a metadata edit)",
                )
            value_enc = self._require_deployment_cipher().encrypt(req.value)

        row = await self._repo.upsert_project_deployment_secret(
            project_id=req.project_id,
            kind=req.kind,
            name=req.name,
            target_path=req.target_path,
            description=req.description,
            value_enc=value_enc,
        )
        if row is None:
            return UpsertProjectDeploymentSecretResponse(found=False)
        return UpsertProjectDeploymentSecretResponse(
            secret=DeploymentSecret(
                kind=row.kind,
                name=row.name,
                target_path=row.target_path,
                description=row.description,
            ),
            found=True,
        )

    async def delete_project_deployment_secret(
        self,
        delete_project_deployment_secret_request: DeleteProjectDeploymentSecretRequest,
    ) -> DeleteProjectDeploymentSecretResponse:
        """Remove one deployment secret; ``deleted=false`` when it was not there."""
        req = delete_project_deployment_secret_request
        if not req.project_id or not req.name:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id and name are required",
            )
        deleted = await self._repo.delete_project_deployment_secret(
            project_id=req.project_id, kind=req.kind, name=req.name,
        )
        return DeleteProjectDeploymentSecretResponse(deleted=deleted)
