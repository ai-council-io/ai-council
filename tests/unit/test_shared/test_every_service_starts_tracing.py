"""Every service the stack runs in a container starts tracing, and its spans have somewhere to go.

WHAT THIS DOES NOT DO:

* It reads source, so it proves a call EXISTS in the module that starts a server — not that the
  call sits on the path that runs first. A ``setup_tracing`` placed after ``await server.serve()``
  would pass here and trace nothing; the smoke leg is what sees spans arrive.
* A server started through a name this walk does not know (``from uvicorn import run``) is not
  seen as a server. That is why every containerised service must yield at least one server module:
  a service whose start went unrecognised fails BY NAME instead of passing as "nothing to check".
* It proves an endpoint is CONFIGURED, not that it is reachable from where the container runs. The
  Windows scan worker is given the Linux host's published port; whether a firewall between the two
  lets it through is in no file.
* Processes outside the compose files — the host workers, claude-bridge, council-agent on a VM —
  are not in the population by construction. They have no collector to export to.

## Why it exists — measured on production, 2026-09-15

The tracing bootstrap had had no caller since the initial commit. Nothing failed: a service that
never starts tracing behaves exactly like one that does, except that Jaeger stays empty, and it had
stayed empty for the life of the project. The same audit found the second way to be silent:
agent-gateway reads its settings under ``AI_COUNCIL_AGENT_GATEWAY_``, so the ``AI_COUNCIL_OTEL_ENDPOINT``
compose gave it was never read, and mcp-server was given no endpoint at all.

The population is DERIVED — from every ``docker-compose*.yml`` git knows in an ``infrastructure``
directory, wherever that directory is, and each service's own source — so a service added next month,
to the base stack or to an overlay, is checked without anyone remembering this file exists. The
overlays are not a detail: the first cut of this gate read only the
base file and passed while all four scan-service flavors, which live only in overlays, had no collector.

A service's environment is read from the file that BUILDS it, and from no other. Compose merges
``environment`` across ``-f`` files, but the dev override is not what an installer runs; merging here
would let a dev-only file vouch for production.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tests.compose_yaml import load_compose_text
from tests.unit.repo_files import repo_files

_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_ENV_PREFIX = "AI_COUNCIL_"


@dataclass
class _ComposeService:
    """One Python service as one compose file builds it."""

    compose: Path
    name: str
    service_dir: Path
    environment: dict[str, str]

    def __str__(self) -> str:
        return f"{self.compose.name} {self.name}"


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _starts_a_server(call: ast.Call) -> bool:
    """gRPC through the shared helper, HTTP through uvicorn, MCP through FastMCP's ``run``."""
    func = call.func
    if _call_name(call) == "serve_grpc":
        return True
    if (
        isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
        and func.value.id == "uvicorn" and func.attr in {"Config", "run"}
    ):
        return True
    return _call_name(call) == "run" and any(kw.arg == "transport" for kw in call.keywords)


def _is_temporal_connect(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute) and func.attr == "connect"
        and isinstance(func.value, ast.Name) and func.value.id == "Client"
    )


def _violations(source: str, where: str) -> list[str]:
    """What one module owes tracing and does not pay. The single predicate every test uses."""
    calls = _calls(ast.parse(source))
    names = {_call_name(call) for call in calls}
    found: list[str] = []
    if any(_starts_a_server(call) for call in calls) and "setup_tracing" not in names:
        found.append(f"{where}: starts a server and never calls setup_tracing")
    if "FastAPI" in names and "instrument_fastapi" not in names:
        found.append(f"{where}: builds a FastAPI app and never calls instrument_fastapi")
    for call in calls:
        if _is_temporal_connect(call) and not any(
            kw.arg == "interceptors" and "TracingInterceptor" in ast.unparse(kw.value)
            for kw in call.keywords
        ):
            found.append(
                f"{where}:{call.lineno}: Client.connect without TracingInterceptor — workflows it "
                "starts begin a new trace instead of joining the request's",
            )
    return found


def _environment(spec: dict[str, object]) -> dict[str, str]:
    env = spec.get("environment") or {}
    if isinstance(env, list):
        pairs = (str(item).partition("=") for item in env)
        return {key: value for key, _, value in pairs}
    return {str(key): str(value) for key, value in dict(env).items()}  # type: ignore[call-overload]


def _stack_compose_files() -> list[Path]:
    """Every compose file of a stack: ``docker-compose*.yml`` in a directory named infrastructure."""
    return [path for path in repo_files("docker-compose*.yml") if path.parent.name == "infrastructure"]


def _python_compose_services(compose_files: Sequence[Path] | None = None) -> list[_ComposeService]:
    """Every service a compose file builds from a Python service directory, file by file."""
    files = _stack_compose_files() if compose_files is None else compose_files
    found: list[_ComposeService] = []
    for compose in files:
        specs = (load_compose_text(compose.read_text()) or {}).get("services") or {}
        for name, spec in specs.items():
            build = spec.get("build")
            dockerfile = build.get("dockerfile", "") if isinstance(build, dict) else ""
            # A service directory is a child of a `services` directory, wherever the repository
            # keeps one; a Dockerfile named relative to another context (vector-base, caddy) is not.
            if Path(dockerfile).parent.parent.name != "services":
                continue
            service_dir = _ROOT / Path(dockerfile).parent
            if (service_dir / "pyproject.toml").is_file():
                found.append(_ComposeService(compose, name, service_dir, _environment(spec)))
    return found


def _env_prefix(service_dir: Path) -> str:
    """The prefix the service's settings read, taken from its own ``SettingsConfigDict``."""
    for config in sorted(service_dir.glob("src/*/config.py")):
        for call in _calls(ast.parse(config.read_text())):
            for kw in call.keywords:
                if kw.arg == "env_prefix" and isinstance(kw.value, ast.Constant):
                    return str(kw.value.value)
    return _DEFAULT_ENV_PREFIX


def _missing_collectors(services: Sequence[_ComposeService]) -> list[str]:
    missing: list[str] = []
    for service in services:
        key = f"{_env_prefix(service.service_dir)}OTEL_ENDPOINT"
        if key not in service.environment:
            missing.append(f"{service}: sets no {key} (the settings read that name, and no other)")
    return missing


def _modules(service_dir: Path) -> list[Path]:
    return sorted(p for p in (service_dir / "src").rglob("*.py") if "tests" not in p.parts)


# --------------------------------------------------------------------------------------------
# Controls: the predicate must be able to say no, on each property, before its silence counts.
# --------------------------------------------------------------------------------------------


def test_the_predicate_refuses_each_kind_of_silence() -> None:
    assert _violations("async def main():\n    await serve_grpc([], port=1)\n", "grpc.py")
    assert _violations("server = uvicorn.Server(uvicorn.Config(app))\n", "http.py")
    assert _violations("uvicorn.run(app)\n", "run.py")
    assert _violations("mcp.run(transport='streamable-http')\n", "mcp.py")
    assert _violations("app = FastAPI()\nsetup_tracing(s)\n", "app.py")
    assert _violations("client = await Client.connect('t:7233', namespace='n')\n", "temporal.py")
    assert _violations(
        "client = await Client.connect('t:7233', interceptors=[SomethingElse()])\n", "other.py",
    )


def test_the_predicate_accepts_a_module_that_pays() -> None:
    source = (
        "setup_tracing(settings)\n"
        "app = FastAPI()\n"
        "instrument_fastapi(app)\n"
        "client = await Client.connect('t:7233', interceptors=[TracingInterceptor()])\n"
        "await serve_grpc([], port=1)\n"
    )
    assert _violations(source, "good.py") == []


def test_the_overlays_are_in_the_population() -> None:
    """CONTROL: a service that lives only in an overlay is missed by a walk of the base file, so the
    walk reads every stack compose file. The dev override is one of them and builds nothing, which
    is what keeps it from vouching for anything."""
    files = {path.relative_to(_ROOT).as_posix() for path in _stack_compose_files()}
    assert {"infrastructure/docker-compose.yml", "infrastructure/docker-compose.override.yml"} <= files, files
    where = {service.name: service.compose.name for service in _python_compose_services()}
    assert where.get("api-gateway") == "docker-compose.yml", where


def test_an_endpoint_only_a_dev_override_supplies_does_not_count(tmp_path: Path) -> None:
    """CONTROL: compose merges ``environment`` across -f files; this walk must not."""
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n"
        "  api-gateway:\n"
        "    build:\n"
        "      context: ..\n"
        "      dockerfile: services/api-gateway/Dockerfile\n"
        "    environment:\n"
        "      AI_COUNCIL_SERVICE_NAME: api-gateway\n",
    )
    (tmp_path / "docker-compose.override.yml").write_text(
        "services:\n"
        "  api-gateway:\n"
        "    environment:\n"
        "      AI_COUNCIL_OTEL_ENDPOINT: http://jaeger:4317\n",
    )
    services = _python_compose_services(sorted(tmp_path.glob("docker-compose*.yml")))

    assert [service.name for service in services] == ["api-gateway"]
    assert _missing_collectors(services) == [
        "docker-compose.yml api-gateway: sets no AI_COUNCIL_OTEL_ENDPOINT "
        "(the settings read that name, and no other)",
    ]


def test_the_prefix_is_read_from_the_service_not_assumed() -> None:
    """CONTROL: agent-gateway is the service whose override made the shared name unreadable."""
    dirs = {service.name: service.service_dir for service in _python_compose_services()}
    assert _env_prefix(dirs["agent-gateway"]) == "AI_COUNCIL_AGENT_GATEWAY_"
    assert _env_prefix(dirs["api-gateway"]) == _DEFAULT_ENV_PREFIX


# --------------------------------------------------------------------------------------------
# The gates.
# --------------------------------------------------------------------------------------------


def test_every_containerised_service_starts_tracing() -> None:
    names_by_dir: dict[Path, list[str]] = {}
    for service in _python_compose_services():
        names_by_dir.setdefault(service.service_dir, []).append(str(service))
    # A floor, not a count: a broken walk and a clean tree must not both read as "no violations".
    assert len(names_by_dir) >= 15, f"the compose walk found only {sorted(names_by_dir)}"

    unrecognised: list[str] = []
    violations: list[str] = []
    for service_dir, names in sorted(names_by_dir.items()):
        server_modules = 0
        for module in _modules(service_dir):
            source = module.read_text()
            if any(_starts_a_server(call) for call in _calls(ast.parse(source))):
                server_modules += 1
            violations.extend(_violations(source, str(module.relative_to(_ROOT))))
        if server_modules == 0:
            unrecognised.extend(names)

    assert not unrecognised, (
        f"no server start was recognised in {unrecognised}: the walk does not know how these "
        "services start, so it cannot say whether they trace"
    )
    assert not violations, "\n".join(violations)


def test_every_containerised_service_is_given_a_collector_under_its_own_prefix() -> None:
    missing = _missing_collectors(_python_compose_services())
    assert not missing, "\n".join(missing)
