"""Resolve project_id to filesystem path via state-service API.

ADR-046 (M4.1, multi-repo): a project is a CONTAINER of 0..N repositories.
The chat's working directory becomes the project root; local repositories
inside the shared clones root are CONTAINER-targeted symlinks
(``/projects/...``) that are dangling on the host, so the bridge builds a
per-project **host view** — a bridge-owned directory of host-valid symlinks
— whenever the direct root cannot serve the host process.

Decision table (``repositories`` from the project API):

* root dir exists, no local repos → the root itself (fully host-valid).
* root dir exists, has local repos → host view (repo links: forge → the real
  clone subdir, local → the host-mapped live tree; plain root files — the
  generated intro — are linked too).
* root missing, zero repos → empty host view (code-less project, chat on).
* root missing, single local repo → legacy direct host path (pre-ADR-046
  projects keep their exact behaviour until their first repos-mode run).
* root missing, several local repos → host view from the live host trees.
* root missing, any forge repo → :class:`ProjectNotAnalyzedError` (analysis
  is what produces the clones).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)


class ProjectNotAnalyzedError(ValueError):
    """A forge project has no on-disk checkout yet (never analyzed).

    Subclasses ``ValueError`` so existing ``except ValueError`` handlers still
    catch it, but the bridge handler catches it FIRST to surface a friendly
    ``needs_analysis`` error (run analysis to enable AI Chat) instead of the
    generic ``invalid_project`` "path does not exist on filesystem".
    """


@dataclass(frozen=True)
class ResolvedProject:
    """Resolved project information."""

    project_id: str
    project_name: str
    project_path: str
    # The project's owner, as the gateway returned it — the chat applies the owner bypass
    # (ADR-120). Empty for a legacy row with no owner: no bypass, the server's safe default.
    owner_id: str = ""


@dataclass
class _CacheEntry:
    project: ResolvedProject
    expires_at: float


class ProjectResolver:
    """Resolves project_id → filesystem path via the API gateway."""

    def __init__(
        self,
        api_gateway_url: str,
        jwt_secret: str,
        cache_ttl: float = 600.0,
        projects_docker_prefix: str = "/projects",
        projects_host_dir: str = "",
        clones_host_dir: str = "",
        views_dir: str = "",
    ) -> None:
        self._api_gateway_url = api_gateway_url.rstrip("/")
        self._jwt_secret = jwt_secret
        self._cache_ttl = cache_ttl
        # Keyed by (caller's token, project): resolving is also the check that the CALLER may
        # see the project — the gateway reads it with their token and answers 404 across
        # companies — so an answer is reusable only by the caller it was given to. Keyed by
        # project alone, one member's resolution let anyone who knew the id skip that check
        # for the whole TTL.
        self._cache: dict[tuple[str, str], _CacheEntry] = {}
        self._docker_prefix = projects_docker_prefix.rstrip("/")
        self._host_dir = projects_host_dir.rstrip("/") if projects_host_dir else ""
        self._clones_host_dir = clones_host_dir.rstrip("/") if clones_host_dir else ""
        # Bridge-owned base for per-project host views (ADR-046). The shared
        # clones root is container-owned (root-owned on disk), so views live
        # in a separate directory the bridge user can write.
        self._views_dir = views_dir.rstrip("/") if views_dir else str(
            Path.home() / ".local" / "share" / "ai-council" / "bridge-views",
        )
        # Long-lived shared client — keeps the keep-alive pool warm
        # across resolve() calls instead of paying TCP+TLS handshake
        # cost on every request.  Lazily initialised so the test
        # suite (which heavily monkeypatches httpx) doesn't have to
        # construct a real network client at import time.
        self._client: httpx.AsyncClient | None = None

    async def resolve(self, project_id: str, user_token: str = "") -> ResolvedProject:
        """Resolve a project_id to its filesystem path.

        Uses an in-memory cache with configurable TTL.
        Raises ValueError if the project is not found or path doesn't exist.
        """
        # Check cache
        key = (user_token, project_id)
        cached = self._cache.get(key)
        if cached and cached.expires_at > time.monotonic():
            return cached.project

        # Call API with user's auth token via the shared keep-alive client
        client = await self._get_client()
        url = f"{self._api_gateway_url}/api/v1/projects/{project_id}"
        headers = {}
        if user_token:
            headers["Authorization"] = f"Bearer {user_token}"
        response = await client.get(url, headers=headers)

        if response.status_code == 404:
            msg = f"Project {project_id} not found"
            raise ValueError(msg)

        if response.status_code != 200:
            msg = f"API error resolving project {project_id}: {response.status_code}"
            raise ValueError(msg)

        data = response.json()
        project_name = data.get("name", "")
        repos = data.get("repositories") or []

        if repos or "repositories" in data:
            project_path = self._resolve_multi_repo(project_id, project_name, repos)
        else:
            # Pre-M1.4 gateway without the ``repositories`` field — legacy
            # single-repo resolution (kept until M8.1).
            provider = (data.get("provider") or "local").strip()
            if provider != "local":
                project_path = self._resolve_forge_path(project_id, project_name)
            else:
                project_path = self._resolve_local_path(project_id, data)

        project = ResolvedProject(
            project_id=project_id,
            project_name=project_name,
            project_path=project_path,
            owner_id=str(data.get("owner_id") or ""),
        )

        # Cache result
        self._cache[key] = _CacheEntry(
            project=project,
            expires_at=time.monotonic() + self._cache_ttl,
        )

        return project

    def _resolve_multi_repo(
        self, project_id: str, project_name: str, repos: list[dict],
    ) -> str:
        """ADR-046 resolution — see the module docstring's decision table."""
        root = (
            Path(self._clones_host_dir) / project_id
            if self._clones_host_dir else None
        )
        root_exists = root is not None and root.is_dir()
        local_repos = [
            r for r in repos if (r.get("provider") or "local") == "local"
        ]
        forge_repos = [
            r for r in repos if (r.get("provider") or "local") != "local"
        ]

        if root_exists and not local_repos:
            return str(root)
        if root_exists:
            assert root is not None
            return self._build_host_view(project_id, repos, root)
        # Root missing from here on.
        if not repos:
            return self._ensure_view_dir(project_id)
        if forge_repos:
            msg = (
                f"Project {project_name or project_id} hasn't been analyzed "
                "yet — there's no code checked out. Run analysis to enable "
                "AI Chat."
            )
            raise ProjectNotAnalyzedError(msg)
        if len(local_repos) == 1:
            # Legacy shape: a single live host tree — keep the exact
            # pre-ADR-046 behaviour (repo dir IS the chat cwd) until the
            # project's first repos-mode analysis builds the root.
            return self._local_repo_host_path(project_id, local_repos[0])
        return self._build_host_view(project_id, repos, None)

    def _local_repo_host_path(self, project_id: str, repo: dict) -> str:
        """Host path of one local repo (container ``/projects`` → host map)."""
        local_path = str(repo.get("local_path") or "")
        if not local_path:
            msg = f"Local repository of project {project_id} has no local_path"
            raise ValueError(msg)
        local_path = self._on_host(local_path)
        if not Path(local_path).is_dir():
            msg = f"Project path {local_path} does not exist on filesystem"
            raise ValueError(msg)
        return local_path

    def _on_host(self, path: str) -> str:
        """The host path of a container path under ``/projects`` — the directory itself included,
        since a project may be the whole mounted directory; any other path unchanged."""
        if not self._host_dir:
            return path
        if path == self._docker_prefix or path.startswith(self._docker_prefix + "/"):
            return self._host_dir + path[len(self._docker_prefix):]
        return path

    def _ensure_view_dir(self, project_id: str) -> str:
        view = Path(self._views_dir) / project_id
        view.mkdir(parents=True, exist_ok=True)
        return str(view)

    def _build_host_view(
        self, project_id: str, repos: list[dict], root: Path | None,
    ) -> str:
        """(Re)build the bridge-owned host view of a multi-repo project.

        Idempotent: stale symlinks are dropped, current ones re-pointed.
        Forge repos link to their real clone subdirectories under the shared
        root; local repos link STRAIGHT to the host-mapped live tree
        (bypassing the container-targeted symlink inside the root, which is
        dangling on the host). Plain files at the root (the generated intro,
        M4.2) are linked as well so vendor CLIs pick them up from the cwd.
        """
        view = Path(self._ensure_view_dir(project_id))
        desired: dict[str, Path] = {}
        for repo in repos:
            name = str(repo.get("name") or "")
            if not name:
                continue
            if (repo.get("provider") or "local") == "local":
                try:
                    desired[name] = Path(
                        self._local_repo_host_path(project_id, repo),
                    )
                except ValueError:
                    logger.warning(
                        "Host view %s: local repo %s target missing — skipped",
                        project_id, name,
                    )
            elif root is not None and (root / name).is_dir():
                desired[name] = root / name
            else:
                logger.warning(
                    "Host view %s: forge repo %s has no clone yet — skipped",
                    project_id, name,
                )
        if root is not None and root.is_dir():
            try:
                for entry in root.iterdir():
                    if entry.is_file() and not entry.is_symlink():
                        desired[entry.name] = entry
            except OSError:
                logger.warning("Host view %s: cannot list root files", project_id)

        try:
            for entry in view.iterdir():
                if entry.is_symlink():
                    target = desired.get(entry.name)
                    try:
                        current = Path(entry.readlink())
                    except OSError:
                        current = None
                    if target is None or current != target:
                        entry.unlink(missing_ok=True)
        except OSError:
            logger.warning("Host view %s: cannot list view dir", project_id)
        for name, target in desired.items():
            link = view / name
            if not link.is_symlink() and not link.exists():
                link.symlink_to(target)
        return str(view)

    def _resolve_forge_path(self, project_id: str, project_name: str) -> str:
        """Host path of a forge project's checkout: ``{clones_host_dir}/<id>``.

        The orchestrator ALWAYS clones into ``/clones/<project_id>``
        (clone_repo.py), a host bind mount, so we build the host path
        deterministically from the project id — NOT from the API's
        ``repository_url``/``local_clone_path``, which can be unset (NULL) even
        when the clone is on disk. No directory there → the project hasn't been
        analyzed yet (analysis is the only thing that produces the checkout AND
        the knowledge graph), so raise the actionable :class:`ProjectNotAnalyzedError`.
        """
        if not self._clones_host_dir:
            msg = (
                f"AI Chat for forge project {project_id} needs the bridge's "
                "AI_COUNCIL_BRIDGE_CLONES_HOST_DIR (host path of the /clones bind "
                "mount) configured."
            )
            raise ValueError(msg)
        path = str(Path(self._clones_host_dir) / project_id)
        if not Path(path).is_dir():
            msg = (
                f"Project {project_name or project_id} hasn't been analyzed yet — "
                "there's no code checked out. Run analysis to enable AI Chat."
            )
            raise ProjectNotAnalyzedError(msg)
        return path

    def _resolve_local_path(self, project_id: str, data: dict) -> str:
        """Host path of a ``provider=local`` project (the /projects → host map)."""
        project_path = str(data.get("repository_url", ""))
        mapped = self._on_host(project_path)
        if mapped != project_path:
            logger.info("Mapped project path: %s → %s", project_path, mapped)
            project_path = mapped
        if not project_path:
            msg = f"Project {project_id} has no repository_url"
            raise ValueError(msg)
        if not Path(project_path).is_dir():
            msg = f"Project path {project_path} does not exist on filesystem"
            raise ValueError(msg)
        return project_path

    async def _get_client(self) -> httpx.AsyncClient:
        """Return the lazily-constructed shared keep-alive client.

        Reusing one client across resolve() calls keeps the underlying
        connection pool warm — every previous revision spun up a fresh
        ``AsyncClient`` per call, paying TCP+TLS handshake cost on
        every chat session start (audit follow-up N8).
        """
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        return self._client

    async def aclose(self) -> None:
        """Close the shared client; called on bridge shutdown.

        Safe to call multiple times — the resolver is idle after this
        and a future ``resolve()`` would lazily build a new client.
        """
        if self._client is not None:
            await self._client.aclose()
            self._client = None
