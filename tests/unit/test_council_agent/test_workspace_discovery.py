"""Unit tests for workspace entrypoint discovery (Model B, M4)."""
from __future__ import annotations

from collections.abc import Callable

from council_agent import workspace_discovery as wd


def _svc(ports: list[dict]) -> dict:
    return {"ports": ports}


def test_heuristic_picks_published_web_port() -> None:
    cfg = {"services": {
        "web": _svc([{"target": 3000, "published": "8080"}]),
        "db": _svc([{"target": 5432, "published": "5432"}]),  # datastore → skip
    }}
    eps = wd.entrypoints_from_compose_config(cfg)
    assert [(e.service, e.port, e.primary) for e in eps] == [("web", 8080, True)]


def test_heuristic_skips_expose_only_ports() -> None:
    # No 'published' → not reachable on localhost → not an entrypoint.
    cfg = {"services": {"web": _svc([{"target": 8000}])}}
    assert wd.entrypoints_from_compose_config(cfg) == []


def test_heuristic_excludes_datastores_even_on_web_port() -> None:
    # Postgres mapped onto :8080 host is still a datastore (target 5432).
    cfg = {"services": {"pg": _svc([{"target": 5432, "published": "8080"}])}}
    assert wd.entrypoints_from_compose_config(cfg) == []


def test_heuristic_multi_service_first_is_primary() -> None:
    cfg = {"services": {
        "api": _svc([{"target": 8000, "published": "18000"}]),
        "ui": _svc([{"target": 80, "published": "18080"}]),
    }}
    eps = wd.entrypoints_from_compose_config(cfg)
    # sorted by service name → api first → api primary.
    assert [(e.service, e.port) for e in eps] == [("api", 18000), ("ui", 18080)]
    assert eps[0].primary and not eps[1].primary


def test_council_file_overrides_heuristic() -> None:
    cfg = {"services": {"web": _svc([{"target": 3000, "published": "8080"}])}}
    file = {"entrypoints": [
        {"service": "ui", "port": 80, "name": "Frontend", "primary": True},
        {"service": "api-gateway", "port": 8000},
    ]}
    eps = wd.resolve_entrypoints(compose_config=cfg, council_file=file)
    assert [(e.service, e.port, e.name, e.primary) for e in eps] == [
        ("ui", 80, "Frontend", True),
        ("api-gateway", 8000, "api-gateway", False),
    ]


def test_council_file_empty_falls_back_to_heuristic() -> None:
    cfg = {"services": {"web": _svc([{"target": 80, "published": "8080"}])}}
    eps = wd.resolve_entrypoints(compose_config=cfg, council_file={"entrypoints": []})
    assert [(e.service, e.port) for e in eps] == [("web", 8080)]


def test_council_file_skips_malformed_entries() -> None:
    file = {"entrypoints": [
        {"service": "ok", "port": 3000},
        {"service": "noport"},          # missing port → skip
        {"port": 8080},                  # missing service → skip
        "garbage",                       # not a dict → skip
    ]}
    eps = wd.entrypoints_from_council_file(file)
    assert [(e.service, e.port) for e in eps] == [("ok", 3000)]


def test_url_composition() -> None:
    e = wd.Entrypoint(service="ui", port=8080, path="/app")
    assert e.url() == "http://localhost:8080/app"
    assert e.url("172.20.0.2") == "http://172.20.0.2:8080/app"
    # path without leading slash is normalized.
    assert wd.Entrypoint("x", 80, path="health").url() == "http://localhost:80/health"


def test_explicit_primary_respected_and_deduped() -> None:
    eps = wd.entrypoints_from_council_file({"entrypoints": [
        {"service": "a", "port": 1},
        {"service": "b", "port": 2, "primary": True},
        {"service": "c", "port": 3, "primary": True},  # second flag cleared
    ]})
    assert [e.primary for e in eps] == [False, True, False]


def test_no_services_yields_nothing() -> None:
    assert wd.entrypoints_from_compose_config({}) == []
    assert wd.resolve_entrypoints(compose_config={}, council_file=None) == []


class TestMultiRepoStandDiscovery:
    """ADR-046 (M5.6): compose stacks live in the repo subdirectories."""

    @staticmethod
    def _fake_config_for(
        dir_map: dict[str, dict],
    ) -> Callable[[str], dict]:
        def _fake(project_dir: str) -> dict:
            import os
            return dir_map.get(os.path.basename(project_dir), {})
        return _fake

    def test_subdir_stacks_aggregate_with_prefixed_names(
        self, tmp_path, monkeypatch,
    ) -> None:
        from council_agent import workspace_discovery as wd

        (tmp_path / "api").mkdir()
        (tmp_path / "api" / "docker-compose.yml").write_text("services: {}\n")
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "compose.yaml").write_text("services: {}\n")
        (tmp_path / "docs").mkdir()  # no compose — skipped

        configs = {
            "api": {"services": {"backend": {"ports": [
                {"target": 8000, "published": 18000}]}}},
            "web": {"services": {"frontend": {"ports": [
                {"target": 5173, "published": 15173}]}}},
        }
        monkeypatch.setattr(
            wd, "_compose_config", self._fake_config_for(configs),
        )
        entries = wd.discover(str(tmp_path))
        assert [(e.name, e.port) for e in entries] == [
            ("api/backend", 18000), ("web/frontend", 15173),
        ]
        assert [e.primary for e in entries] == [True, False]

    def test_root_compose_keeps_legacy_single_stack_path(
        self, tmp_path, monkeypatch,
    ) -> None:
        from council_agent import workspace_discovery as wd

        (tmp_path / "docker-compose.yml").write_text("services: {}\n")
        (tmp_path / "api").mkdir()
        (tmp_path / "api" / "docker-compose.yml").write_text("services: {}\n")

        def _root_only(project_dir: str) -> dict:
            assert project_dir == str(tmp_path)
            return {"services": {"app": {"ports": [
                {"target": 3000, "published": 3000}]}}}

        monkeypatch.setattr(wd, "_compose_config", _root_only)
        entries = wd.discover(str(tmp_path))
        assert [(e.name, e.service) for e in entries] == [("app", "app")]

    def test_no_compose_anywhere_yields_empty(self, tmp_path) -> None:
        from council_agent import workspace_discovery as wd

        (tmp_path / "plain").mkdir()
        assert wd.discover(str(tmp_path)) == []


class TestListeningProbe:
    """Discovery answers "what does the compose file DECLARE", which is not the
    same question as "what is running" — and the second is the one an agent
    about to verify a change is actually asking.

    Measured 2026-07-29: ``workspace-env status`` printed "Entrypoints (open
    these):" over a stand where ``compose up`` had failed and nothing was
    listening. The worker read it, said "The stack is running!", and only caught
    itself one command later. A tool that reports intent in the grammar of state
    is how an agent ends up verifying a change against a dead port — or claiming
    it did.
    """

    def test_a_bound_port_reads_as_listening(self) -> None:
        import socket

        from council_agent import workspace_discovery as wd

        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            assert wd.port_is_listening(srv.getsockname()[1]) is True

    def test_a_closed_port_reads_as_not_listening(self) -> None:
        from council_agent import workspace_discovery as wd

        from tests.free_port import free_port

        # A port nothing holds — taken below the ephemeral range, where no other worker's
        # server or outgoing connection can land on it between the probe and the check.
        assert wd.port_is_listening(free_port()) is False

    def test_main_marks_each_entrypoint_with_what_is_actually_there(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        import json
        import socket

        from council_agent import workspace_discovery as wd

        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            live = srv.getsockname()[1]
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                dead = probe.getsockname()[1]

            (tmp_path / "docker-compose.yml").write_text("services: {}\n")
            monkeypatch.setattr(wd, "_compose_config", lambda _d: {"services": {
                "up": {"ports": [{"target": 3000, "published": live}]},
                "down": {"ports": [{"target": 8080, "published": dead}]},
            }})

            assert wd.main([str(tmp_path)]) == 0
            payload = json.loads(capsys.readouterr().out)

        by_service = {e["service"]: e["listening"] for e in payload}
        assert by_service == {"up": True, "down": False}


class TestExternalBaseImages:
    """What the stand must fetch for itself.

    The VM's pull-through cache fronts Docker Hub only — dockerd has no
    `registry-mirrors` equivalent for other registries — so everything else goes
    upstream over the host's link. Measured 2026-07-31 inside a stand, same second:
    `registry-1.docker.io/v2/` 1.18 s, `ghcr.io/v2/` 27.1 s. A worker could not
    fetch `ghcr.io/astral-sh/uv:python3.11-bookworm-slim` during `compose build`
    and reported the task BLOCKED — while a plain `docker pull` of that same ref
    from that same stand worked, because dockerd retries where BuildKit gives up.

    Derived from the project's Dockerfiles, never listed: a service that starts
    using a new registry next month must not need anybody to remember this file.
    """

    def test_a_registry_host_is_recognised_by_its_shape(self) -> None:
        from council_agent import workspace_discovery as wd

        assert wd.is_external_registry("ghcr.io/astral-sh/uv:python3.11")
        assert wd.is_external_registry("gcr.io/distroless/static-debian12:nonroot")
        assert wd.is_external_registry("registry.example.com:5000/team/app:1")

    def test_hub_refs_are_left_to_the_mirror(self) -> None:
        from council_agent import workspace_discovery as wd

        assert not wd.is_external_registry("node:20-alpine")
        assert not wd.is_external_registry("library/python:3.11-slim")
        assert not wd.is_external_registry("caddy:2.10.2-builder")

    def test_stage_names_and_variables_are_not_images(self) -> None:
        """`FROM base AS deps` and `FROM ${IMAGE}` would otherwise read as bare Hub
        refs and be pulled — one does not exist, the other is unresolvable."""
        from council_agent import workspace_discovery as wd

        assert not wd.is_external_registry("base")
        assert not wd.is_external_registry("${VECTOR_BASE_IMAGE}")
        assert not wd.is_external_registry("$REGISTRY/team/app:1")

    def test_parses_every_from_form_a_dockerfile_uses(self) -> None:
        from council_agent import workspace_discovery as wd

        refs = wd.base_images_from_dockerfile(
            "ARG X=1\n"
            "FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim AS wheels\n"
            "FROM --platform=$BUILDPLATFORM gcr.io/distroless/static:nonroot AS run\n"
            "from ghcr.io/astral-sh/uv:python3.11-bookworm-slim\n"  # dup, lowercase
            "FROM node:20-alpine\n"
            "FROM wheels AS final\n",
        )
        assert refs == [
            "ghcr.io/astral-sh/uv:python3.11-bookworm-slim",
            "gcr.io/distroless/static:nonroot",
        ]

    def test_reads_the_dockerfiles_compose_actually_builds(
        self, tmp_path, monkeypatch,  # noqa: ANN001
    ) -> None:
        """A stray Dockerfile in the tree is not what will be built."""
        from council_agent import workspace_discovery as wd

        (tmp_path / "docker-compose.yml").write_text("services: {}\n")
        (tmp_path / "svc").mkdir()
        (tmp_path / "svc" / "Dockerfile").write_text(
            "FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim\n",
        )
        (tmp_path / "Dockerfile.unused").write_text("FROM gcr.io/nobody/asks:1\n")
        monkeypatch.setattr(wd, "_compose_config", lambda _d: {"services": {
            "svc": {"build": {"context": ".", "dockerfile": "svc/Dockerfile"}},
            "db": {"image": "postgres:16"},
        }})
        assert wd.external_base_images(str(tmp_path)) == [
            "ghcr.io/astral-sh/uv:python3.11-bookworm-slim",
        ]

    def test_a_missing_dockerfile_is_skipped_not_fatal(
        self, tmp_path, monkeypatch,  # noqa: ANN001
    ) -> None:
        from council_agent import workspace_discovery as wd

        (tmp_path / "docker-compose.yml").write_text("services: {}\n")
        monkeypatch.setattr(wd, "_compose_config", lambda _d: {"services": {
            "gone": {"build": {"context": ".", "dockerfile": "nope/Dockerfile"}},
        }})
        assert wd.external_base_images(str(tmp_path)) == []

    def test_finds_a_compose_file_one_level_down(
        self, tmp_path, monkeypatch,  # noqa: ANN001
    ) -> None:
        """The repository whose compose lives in `infrastructure/` is the normal
        case. Looking only at the root found nothing and reported success — caught
        against a live stand, not by a test, which is why this one exists."""
        from council_agent import workspace_discovery as wd

        infra = tmp_path / "infrastructure"
        infra.mkdir()
        (infra / "docker-compose.yml").write_text("services: {}\n")
        (tmp_path / "svc").mkdir()
        (tmp_path / "svc" / "Dockerfile").write_text(
            "FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim\n",
        )
        monkeypatch.setattr(wd, "_compose_config", lambda _d: {"services": {
            "svc": {"build": {"context": "..", "dockerfile": "svc/Dockerfile"}},
        }})
        assert wd.external_base_images(str(tmp_path)) == [
            "ghcr.io/astral-sh/uv:python3.11-bookworm-slim",
        ]


class TestMainTellsAnEmptyAnswerFromABadDirectory:
    """``main`` returned 0 on every path, so a typo'd project dir printed ``[]``
    and exited clean — indistinguishable, to the shell that calls it, from a
    stack that genuinely declares no entrypoints. ``workspace-env`` already has
    a branch for the failure (``could not resolve entrypoints``); nothing could
    ever reach it.
    """

    def test_a_directory_with_no_stack_is_an_empty_answer_not_an_error(
        self, tmp_path, capsys,
    ) -> None:
        assert wd.main([str(tmp_path)]) == 0
        assert capsys.readouterr().out.strip() == "[]"

    def test_a_project_dir_that_is_not_a_directory_fails_and_says_so(
        self, tmp_path, capsys,
    ) -> None:
        missing = tmp_path / "typo"
        assert wd.main([str(missing)]) != 0
        captured = capsys.readouterr()
        assert captured.out == ""          # no `[]` a caller could parse as an answer
        assert "typo" in captured.err       # names what it could not read

    def test_external_images_also_refuses_a_bad_directory(
        self, tmp_path, capsys,
    ) -> None:
        assert wd.main(["--external-images", str(tmp_path / "typo")]) != 0
        assert capsys.readouterr().out == ""

    def test_help_is_answered_rather_than_read_as_a_directory(self, capsys) -> None:
        # The workspace image's build-time smoke check runs `--help`; it used to
        # "pass" by being treated as a project dir that happens not to exist.
        assert wd.main(["--help"]) == 0
        assert "workspace_discovery" in capsys.readouterr().out
