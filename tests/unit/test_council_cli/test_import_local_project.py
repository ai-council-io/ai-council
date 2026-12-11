"""Unit tests for ``council-cli import-local-project`` (T2.4, ADR-024)."""
from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import pytest
from council_cli import main as cli_main
from typer.testing import CliRunner

# --------------------------------------------------------------------------- #
# Lightweight doubles for the proto message surface — Typer invokes the       #
# command synchronously so we patch the async worker's gRPC stub.             #
# --------------------------------------------------------------------------- #


@dataclass
class _ProtoProject:
    id: str = ""
    provider: str = ""
    canonical_url: str = ""


@dataclass
class _UpdateResp:
    project: _ProtoProject


def _patch_stub(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.update_project_forge_identity = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.update_project_forge_identity = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "ai_council_shared.grpc_client.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


_BASE_ARGS = [
    "import-local-project",
    "--project-id", "proj-1",
    "--canonical-url", "https://github.com/acme/alpha",
    "--provider", "github",
    "--provider-project-id", "acme/alpha",
]


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


class TestHappyPath:
    def test_prints_success_and_exits_zero(self, runner: CliRunner) -> None:
        patcher, stub, ch = _patch_stub(
            _UpdateResp(
                project=_ProtoProject(
                    id="proj-1",
                    provider="github",
                    canonical_url="https://github.com/acme/alpha",
                ),
            ),
        )
        with patcher:
            result = runner.invoke(cli_main.app, _BASE_ARGS)

        assert result.exit_code == cli_main.EXIT_OK
        assert "OK: project proj-1 migrated" in result.output
        assert "provider=github" in result.output
        stub.update_project_forge_identity.assert_awaited_once()
        req = stub.update_project_forge_identity.await_args.args[0]
        assert req.project_id == "proj-1"
        assert req.canonical_url == "https://github.com/acme/alpha"
        assert req.provider == "github"
        assert req.provider_project_id == "acme/alpha"
        ch.close.assert_called_once()

    def test_optional_flags_forwarded(self, runner: CliRunner) -> None:
        patcher, stub, _ch = _patch_stub(
            _UpdateResp(project=_ProtoProject(id="proj-1", provider="gitlab", canonical_url="x")),
        )
        with patcher:
            result = runner.invoke(
                cli_main.app,
                [
                    "import-local-project",
                    "--project-id", "proj-1",
                    "--canonical-url", "https://gitlab.com/acme/x",
                    "--provider", "gitlab",
                    "--provider-project-id", "42",
                    "--default-branch", "develop",
                    "--owner-id", "user-1",
                ],
            )
        assert result.exit_code == cli_main.EXIT_OK
        req = stub.update_project_forge_identity.await_args.args[0]
        assert req.default_branch == "develop"
        assert req.owner_id == "user-1"


class TestErrorMapping:
    @pytest.mark.parametrize(
        ("status", "expected_exit"),
        [
            (grpclib.const.Status.INVALID_ARGUMENT, cli_main.EXIT_VALIDATION),
            (grpclib.const.Status.NOT_FOUND, cli_main.EXIT_NOT_FOUND),
            (grpclib.const.Status.ALREADY_EXISTS, cli_main.EXIT_DUPLICATE),
        ],
    )
    def test_grpc_status_maps_to_exit_code(
        self,
        runner: CliRunner,
        status: grpclib.const.Status,
        expected_exit: int,
    ) -> None:
        patcher, _stub, _ch = _patch_stub(grpclib.GRPCError(status, f"{status.name} from test"))
        with patcher:
            result = runner.invoke(cli_main.app, _BASE_ARGS)
        assert result.exit_code == expected_exit
        assert "ERROR" in (result.stderr or result.output)

    def test_unknown_grpc_status_falls_through_to_transport(
        self, runner: CliRunner,
    ) -> None:
        patcher, _stub, _ch = _patch_stub(
            grpclib.GRPCError(grpclib.const.Status.UNAUTHENTICATED, "no auth"),
        )
        with patcher:
            result = runner.invoke(cli_main.app, _BASE_ARGS)
        assert result.exit_code == cli_main.EXIT_TRANSPORT

    def test_transport_failure_exits_transport(self, runner: CliRunner) -> None:
        patcher, _stub, ch = _patch_stub(ConnectionError("state-service down"))
        with patcher:
            result = runner.invoke(cli_main.app, _BASE_ARGS)
        assert result.exit_code == cli_main.EXIT_TRANSPORT
        # Channel is still closed even after a transport failure — no leak.
        ch.close.assert_called_once()


class TestCLISurface:
    def test_help_exits_zero(self, runner: CliRunner) -> None:
        result = runner.invoke(cli_main.app, ["--help"])
        assert result.exit_code == 0
        assert "council-cli" in result.output
        assert "import-local-project" in result.output

    def test_missing_required_flag_exits_nonzero(self, runner: CliRunner) -> None:
        result = runner.invoke(
            cli_main.app,
            ["import-local-project", "--project-id", "p"],
        )
        # typer/click return exit_code=2 on missing required options.
        assert result.exit_code != 0
