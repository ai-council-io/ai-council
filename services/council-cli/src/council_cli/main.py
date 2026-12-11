"""Entry point + typer app for council-cli.

Currently wires one command — ``import-local-project`` (T2.4) — that
migrates a legacy ``local://<id>`` project row onto a real forge identity
via the state-service gRPC RPC ``UpdateProjectForgeIdentity``.

The CLI connects **directly** to state-service (not through api-gateway)
because it is an admin/ops tool intended to run on or near the council
host where state-service is reachable. That keeps the migration path
free of the session-auth token dance and makes the blast radius explicit:
running council-cli requires network-level access to the gRPC port.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass

import grpclib
import typer
from ai_council_shared.forge_providers import PROJECT_PROVIDER_KEYS, forge_names

app = typer.Typer(
    name="council-cli",
    help="Operator CLI for AI Council. Currently supports project migration (T2.4).",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _root() -> None:
    """Force typer to treat ``app`` as a multi-command group.

    Without a callback (or a second ``@app.command``) typer collapses the
    single registered command into the top-level invocation — i.e.
    ``council-cli --project-id ...`` would work and
    ``council-cli import-local-project --project-id ...`` would be
    rejected as an unexpected argument. T2.4 ships one command but the
    group shape is the contract the roadmap commits to
    (``council-cli register-github-app`` is documented as a future
    addition in ADR-024/roadmap §1 risks).
    """


# --------------------------------------------------------------------------- #
# Exit codes — fixed contract so scripts wrapping the CLI can branch on them. #
# --------------------------------------------------------------------------- #

EXIT_OK = 0
EXIT_VALIDATION = 1
EXIT_NOT_FOUND = 2
EXIT_DUPLICATE = 3
EXIT_TRANSPORT = 4


@dataclass
class ImportResult:
    """Return-shape from the import command, useful for programmatic tests."""

    exit_code: int
    project_id: str = ""
    canonical_url: str = ""
    provider: str = ""
    message: str = ""


@app.command("import-local-project")
def import_local_project(
    project_id: str = typer.Option(
        ...,
        "--project-id",
        help="UUID of the legacy project to migrate.",
    ),
    canonical_url: str = typer.Option(
        ...,
        "--canonical-url",
        help="New forge canonical URL (e.g. https://github.com/acme/alpha).",
    ),
    provider: str = typer.Option(
        ...,
        "--provider",
        help=f"Target provider — one of {forge_names(PROJECT_PROVIDER_KEYS)}.",
    ),
    provider_project_id: str = typer.Option(
        "",
        "--provider-project-id",
        help=(
            "Forge-internal id, as the forge's own API names the repository. "
            f"Required when --provider is a forge ({forge_names()})."
        ),
    ),
    default_branch: str = typer.Option(
        "",
        "--default-branch",
        help="Optional — empty keeps current column value.",
    ),
    owner_id: str = typer.Option(
        "",
        "--owner-id",
        help="Optional — empty keeps current column value.",
    ),
    state_host: str = typer.Option(
        "state-service:50054",
        "--state-host",
        envvar="AI_COUNCIL_STATE_SERVICE_HOST",
        help="State-service gRPC address.",
    ),
) -> None:
    """Migrate a legacy ``local://`` project row onto a forge identity.

    Example:

        council-cli import-local-project \\
            --project-id 4a253261-0243-41d0-90dd-cb799fd52366 \\
            --canonical-url https://github.com/acme/alpha \\
            --provider github \\
            --provider-project-id acme/alpha
    """
    result = asyncio.run(
        _do_import(
            project_id=project_id,
            canonical_url=canonical_url,
            provider=provider,
            provider_project_id=provider_project_id,
            default_branch=default_branch,
            owner_id=owner_id,
            state_host=state_host,
        ),
    )
    if result.exit_code == EXIT_OK:
        typer.echo(
            f"OK: project {result.project_id} migrated to "
            f"provider={result.provider} canonical_url={result.canonical_url}",
        )
    else:
        typer.echo(f"ERROR ({result.exit_code}): {result.message}", err=True)
    raise typer.Exit(code=result.exit_code)


async def _do_import(
    *,
    project_id: str,
    canonical_url: str,
    provider: str,
    provider_project_id: str,
    default_branch: str,
    owner_id: str,
    state_host: str,
) -> ImportResult:
    """Async worker — separated so tests can drive it without Typer's runner.

    Imports of ai_council_proto / ai_council_shared live inside the
    function so unit tests can mock at the ``council_cli.main`` symbol
    without triggering a real gRPC dial during import. That mirrors the
    pattern other ops tools in this repo follow (activity modules).
    """
    # pylint: disable=import-outside-toplevel
    from ai_council_proto.ai_council.state.v1 import (
        StateServiceStub,
        UpdateProjectForgeIdentityRequest,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    stub, channel = create_stub(StateServiceStub, state_host)
    try:
        try:
            resp = await stub.update_project_forge_identity(
                UpdateProjectForgeIdentityRequest(
                    project_id=project_id,
                    provider=provider,
                    canonical_url=canonical_url,
                    provider_project_id=provider_project_id,
                    default_branch=default_branch,
                    owner_id=owner_id,
                ),
            )
        except grpclib.GRPCError as exc:
            return _translate_grpc_error(exc)
        except Exception as exc:  # noqa: BLE001 — transport-level catch-all
            return ImportResult(
                exit_code=EXIT_TRANSPORT,
                message=f"transport error: {exc}",
            )
    finally:
        await close_channel_safely(channel)

    p = resp.project
    return ImportResult(
        exit_code=EXIT_OK,
        project_id=p.id,
        canonical_url=p.canonical_url,
        provider=p.provider,
    )


def _translate_grpc_error(exc: grpclib.GRPCError) -> ImportResult:
    """Map state-service error codes to the CLI exit-code contract.

    The state-service servicer (T2.4) raises:
      * INVALID_ARGUMENT — input failed validation → EXIT_VALIDATION
      * NOT_FOUND — project_id doesn't exist → EXIT_NOT_FOUND
      * ALREADY_EXISTS — duplicate canonical_url → EXIT_DUPLICATE
    Any other status falls through to EXIT_TRANSPORT so wrapping scripts
    don't accidentally treat an unknown failure as recoverable.
    """
    status = exc.status
    message = exc.message or str(exc)
    if status == grpclib.const.Status.INVALID_ARGUMENT:
        return ImportResult(exit_code=EXIT_VALIDATION, message=message)
    if status == grpclib.const.Status.NOT_FOUND:
        return ImportResult(exit_code=EXIT_NOT_FOUND, message=message)
    if status == grpclib.const.Status.ALREADY_EXISTS:
        return ImportResult(exit_code=EXIT_DUPLICATE, message=message)
    return ImportResult(
        exit_code=EXIT_TRANSPORT,
        message=f"state-service error ({status.name}): {message}",
    )


if __name__ == "__main__":  # pragma: no cover — delegated to __main__.py
    sys.exit(app())
