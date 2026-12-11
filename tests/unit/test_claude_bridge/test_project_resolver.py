"""Tests for project path resolution."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_bridge.project_resolver import ProjectNotAnalyzedError, ProjectResolver


def _make_response(status_code: int, json_data: dict | None = None) -> MagicMock:
    """Create a mock httpx response (json() is sync in httpx)."""
    resp = MagicMock()
    resp.status_code = status_code
    if json_data is not None:
        resp.json.return_value = json_data
    return resp


class TestProjectResolver:
    """Test project_id -> filesystem path resolution."""

    @pytest.fixture
    def resolver(self) -> ProjectResolver:
        return ProjectResolver(api_gateway_url="http://localhost:8000", jwt_secret="test-secret")

    async def test_resolve_calls_api(self, resolver: ProjectResolver) -> None:
        mock_response = _make_response(200, {
            "id": "proj-uuid",
            "name": "my-project",
            "repository_url": "/tmp",  # /tmp exists on the test host
        })

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client

            result = await resolver.resolve("proj-uuid")

        assert result.project_path == "/tmp"
        assert result.project_name == "my-project"

    async def test_resolve_caches_result(self, resolver: ProjectResolver) -> None:
        mock_response = _make_response(200, {
            "id": "proj-uuid",
            "name": "cached-project",
            "repository_url": "/tmp",
        })

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client

            result1 = await resolver.resolve("proj-uuid")
            result2 = await resolver.resolve("proj-uuid")

        assert result1.project_name == "cached-project"
        assert result2.project_name == "cached-project"
        # API should be called only once due to caching
        mock_client.get.assert_called_once()

    async def test_the_cache_answers_only_the_caller_who_asked(
        self, resolver: ProjectResolver,
    ) -> None:
        """Resolving a project is also the check that the CALLER may see it: the gateway reads
        the project with the caller's own token and answers 404 across companies. A cache keyed
        by project alone let a second caller skip that check for ten minutes and open a chat
        whose working tree was another company's clone."""
        seen = _make_response(200, {"id": "p", "name": "acme", "repository_url": "/tmp"})
        hidden = _make_response(404)

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.side_effect = [seen, hidden]
            mock_client_fn.return_value = mock_client

            await resolver.resolve("p", user_token="token-of-acme-member")
            with pytest.raises(ValueError, match="not found"):
                await resolver.resolve("p", user_token="token-of-another-company")

        assert mock_client.get.await_count == 2

    async def test_the_project_owner_travels_with_the_resolution(
        self, resolver: ProjectResolver,
    ) -> None:
        """The chat applies the owner bypass (ADR-120), and the owner is a fact of the project
        the gateway already returned — not a second question to ask."""
        mock_response = _make_response(200, {
            "id": "p", "name": "acme", "repository_url": "/tmp", "owner_id": "u-owner",
        })
        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client
            result = await resolver.resolve("p", user_token="t")
        assert result.owner_id == "u-owner"

    async def test_resolve_api_404_raises(self, resolver: ProjectResolver) -> None:
        mock_response = _make_response(404)

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client

            with pytest.raises(ValueError, match="not found"):
                await resolver.resolve("nonexistent-uuid")

    async def test_resolve_validates_path_exists(self, resolver: ProjectResolver) -> None:
        mock_response = _make_response(200, {
            "id": "proj-uuid",
            "name": "ghost",
            "repository_url": "/nonexistent/path/to/nowhere",
        })

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client

            with pytest.raises(ValueError, match="does not exist"):
                await resolver.resolve("proj-uuid")

    async def test_cache_expires(self, resolver: ProjectResolver) -> None:
        """Cache entries expire after TTL."""
        resolver._cache_ttl = 0.1  # 100ms for test

        mock_response = _make_response(200, {
            "id": "proj-uuid",
            "name": "expiring",
            "repository_url": "/tmp",
        })

        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client

            await resolver.resolve("proj-uuid")
            time.sleep(0.15)  # Wait for cache expiry
            await resolver.resolve("proj-uuid")

        assert mock_client.get.call_count == 2


def _resolve(resolver: ProjectResolver, json_data: dict):
    """Drive resolve() with a mocked API response."""
    mock_response = _make_response(200, json_data)

    async def run():  # noqa: ANN202 — local helper
        with patch.object(resolver, "_get_client") as mock_client_fn:
            mock_client = AsyncMock()
            mock_client.get.return_value = mock_response
            mock_client_fn.return_value = mock_client
            return await resolver.resolve(json_data["id"])

    return run()


class TestForgeProjectResolution:
    """Forge projects keep their checkout in the /clones bind mount; the bridge
    maps /clones/<id> → {clones_host_dir}/<id> and, when there's no checkout,
    raises ProjectNotAnalyzedError (→ a friendly 'analyze first' UI state)."""

    async def test_forge_clone_path_mapped_to_host(self, tmp_path: Path) -> None:
        # Simulate an analyzed forge project: /clones/<id> exists on the host.
        clone = tmp_path / "proj-uuid"
        clone.mkdir()
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            clones_host_dir=str(tmp_path),
        )
        result = await _resolve(resolver, {
            "id": "proj-uuid", "name": "TabKit", "provider": "gitlab",
            "repository_url": "/clones/proj-uuid",
        })
        assert result.project_path == str(clone)

    async def test_forge_without_checkout_raises_needs_analysis(
        self, tmp_path: Path,
    ) -> None:
        # Never-analyzed forge: the API path is the bare git URL, no checkout.
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            clones_host_dir=str(tmp_path),
        )
        with pytest.raises(ProjectNotAnalyzedError, match="analyzed"):
            await _resolve(resolver, {
                "id": "proj-uuid", "name": "TabKit", "provider": "gitlab",
                "repository_url": "https://gitlab.example.com/in/TabKit.git",
            })

    async def test_forge_clone_dir_missing_raises_needs_analysis(
        self, tmp_path: Path,
    ) -> None:
        # Analyzed-looking path but the dir isn't there (clone gone) → analyze.
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            clones_host_dir=str(tmp_path),
        )
        with pytest.raises(ProjectNotAnalyzedError):
            await _resolve(resolver, {
                "id": "gone", "name": "Gone", "provider": "gitlab",
                "repository_url": "/clones/gone",
            })

    async def test_forge_without_clones_host_dir_is_config_error(self) -> None:
        # Bridge not told where the /clones bind mount lives on the host →
        # config error (ValueError → invalid_project), NOT 'analyze first'.
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            clones_host_dir="",
        )
        with pytest.raises(ValueError, match="CLONES_HOST_DIR") as exc:
            await _resolve(resolver, {
                "id": "proj-uuid", "name": "TabKit", "provider": "gitlab",
                "repository_url": "/clones/proj-uuid",
            })
        assert not isinstance(exc.value, ProjectNotAnalyzedError)

    async def test_local_project_prefix_still_mapped(self, tmp_path: Path) -> None:
        # Local projects keep the /projects → host mapping, unaffected.
        src = tmp_path / "myrepo"
        src.mkdir()
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            projects_host_dir=str(tmp_path),
        )
        result = await _resolve(resolver, {
            "id": "p", "name": "myrepo", "provider": "local",
            "repository_url": "/projects/myrepo",
        })
        assert result.project_path == str(src)

    async def test_a_project_of_the_whole_projects_directory_is_mapped(self, tmp_path: Path) -> None:
        # The stack mounts AI_COUNCIL_PROJECTS_DIR at /projects, and a project may be that
        # directory itself (the open-tree leg's stack mounts one repository there); analysis
        # reads it, so the chat must find it on the host too.
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            projects_host_dir=str(tmp_path),
        )
        result = await _resolve(resolver, {
            "id": "p", "name": "projects", "provider": "local", "repository_url": "/projects",
        })
        assert result.project_path == str(tmp_path)

    async def test_a_path_that_only_starts_with_the_prefix_is_not_mapped(self, tmp_path: Path) -> None:
        # Control: /projectsX is not under /projects.
        (tmp_path / "X").mkdir()
        resolver = ProjectResolver(
            api_gateway_url="http://localhost:8000", jwt_secret="s",
            projects_host_dir=str(tmp_path),
        )
        with pytest.raises(ValueError, match="/projectsX does not exist"):
            await _resolve(resolver, {
                "id": "p", "name": "x", "provider": "local", "repository_url": "/projectsX",
            })


class TestMultiRepoResolution:
    """ADR-046 (M4.1): decision table over the ``repositories`` field."""

    @staticmethod
    def _resolver(tmp_path: Path) -> ProjectResolver:
        return ProjectResolver(
            api_gateway_url="http://localhost:8000",
            jwt_secret="s",
            projects_host_dir=str(tmp_path / "projects"),
            clones_host_dir=str(tmp_path / "clones"),
            views_dir=str(tmp_path / "views"),
        )

    @staticmethod
    async def _resolve(resolver: ProjectResolver, data: dict) -> str:
        mock_response = _make_response(200, data)
        client = MagicMock()
        client.get = AsyncMock(return_value=mock_response)
        with patch.object(resolver, "_get_client", AsyncMock(return_value=client)):
            project = await resolver.resolve(data["id"])
        return project.project_path

    @staticmethod
    def _repo(name: str, provider: str, local_path: str = "") -> dict:
        return {
            "id": f"r-{name}", "project_id": "p-1", "name": name,
            "provider": provider, "canonical_url": f"x://{name}",
            "local_path": local_path or None,
        }

    async def test_a_local_repository_of_the_whole_projects_directory_is_mapped(self, tmp_path: Path) -> None:
        # The open-tree leg's live run: a project created from /projects carries one local
        # repository whose local_path is /projects itself; the chat answered "does not exist".
        (tmp_path / "projects").mkdir()
        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-1", "name": "P",
            "repositories": [self._repo("projects", "local", "/projects")],
        })
        assert path == str(tmp_path / "projects")

    async def test_root_with_forge_only_returns_root(self, tmp_path: Path) -> None:
        root = tmp_path / "clones" / "p-1"
        (root / "api").mkdir(parents=True)
        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-1", "name": "P",
            "repositories": [self._repo("api", "gitlab")],
        })
        assert path == str(root)

    async def test_root_with_local_repo_builds_host_view(
        self, tmp_path: Path,
    ) -> None:
        live = tmp_path / "projects" / "web"
        (live / "src").mkdir(parents=True)
        (live / "src" / "a.py").write_text("x=1")
        root = tmp_path / "clones" / "p-1"
        (root / "api").mkdir(parents=True)
        # Container-targeted symlink (dangling on host) — must be bypassed.
        (root / "web").symlink_to("/projects/web")
        (root / "CLAUDE.md").write_text("intro")

        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-1", "name": "P",
            "repositories": [
                self._repo("api", "gitlab"),
                self._repo("web", "local", "/projects/web"),
            ],
        })
        view = Path(path)
        assert view == tmp_path / "views" / "p-1"
        # Forge repo links to the real clone dir; local to the HOST tree.
        assert (view / "api").readlink() == root / "api"
        assert (view / "web").readlink() == live
        assert (view / "web" / "src" / "a.py").exists()
        # Root plain files (generated intro) are linked into the view.
        assert (view / "CLAUDE.md").read_text() == "intro"

    async def test_zero_repos_allows_chat_with_empty_view(
        self, tmp_path: Path,
    ) -> None:
        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-empty", "name": "P", "repositories": [],
        })
        assert Path(path).is_dir()
        assert list(Path(path).iterdir()) == []

    async def test_no_root_forge_repo_needs_analysis(self, tmp_path: Path) -> None:
        resolver = self._resolver(tmp_path)
        mock_response = _make_response(200, {
            "id": "p-f", "name": "P",
            "repositories": [self._repo("api", "gitlab")],
        })
        client = MagicMock()
        client.get = AsyncMock(return_value=mock_response)
        with patch.object(resolver, "_get_client", AsyncMock(return_value=client)), \
                pytest.raises(ProjectNotAnalyzedError):
            await resolver.resolve("p-f")

    async def test_no_root_single_local_keeps_legacy_direct_path(
        self, tmp_path: Path,
    ) -> None:
        live = tmp_path / "projects" / "app"
        live.mkdir(parents=True)
        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-l", "name": "P",
            "repositories": [self._repo("app", "local", "/projects/app")],
        })
        assert path == str(live)

    async def test_no_root_two_locals_build_view(self, tmp_path: Path) -> None:
        for name in ("a", "b"):
            (tmp_path / "projects" / name).mkdir(parents=True)
        path = await self._resolve(self._resolver(tmp_path), {
            "id": "p-2l", "name": "P",
            "repositories": [
                self._repo("a", "local", "/projects/a"),
                self._repo("b", "local", "/projects/b"),
            ],
        })
        view = Path(path)
        assert (view / "a").readlink() == tmp_path / "projects" / "a"
        assert (view / "b").readlink() == tmp_path / "projects" / "b"

    async def test_view_rebuild_drops_stale_links(self, tmp_path: Path) -> None:
        live = tmp_path / "projects" / "web"
        live.mkdir(parents=True)
        resolver = self._resolver(tmp_path)
        view = Path(tmp_path / "views" / "p-1")
        view.mkdir(parents=True)
        (view / "gone").symlink_to(live)  # stale from a removed repo

        root = tmp_path / "clones" / "p-1"
        (root / "api").mkdir(parents=True)
        path = await self._resolve(resolver, {
            "id": "p-1", "name": "P",
            "repositories": [
                self._repo("api", "gitlab"),
                self._repo("web", "local", "/projects/web"),
            ],
        })
        assert not (Path(path) / "gone").exists()
        assert (Path(path) / "web").is_symlink()
