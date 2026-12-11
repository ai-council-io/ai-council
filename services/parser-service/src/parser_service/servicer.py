from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path

from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.parser.v1 import (
    AstNode,
    CodeSearchFileCap,
    CodeSearchMatch,
    CodeSearchRequest,
    CodeSearchResponse,
    ParseFileRequest,
    ParseFileResponse,
    ParseProjectRequest,
    ParseProjectResponse,
    ParserServiceBase,
    ParseStatus,
    ReadSourceSnippetRequest,
    ReadSourceSnippetResponse,
)
from ai_council_shared.file_discovery import (
    detect_languages,
    resolve_language_extensions,
    tree_sitter_grammar,
    walk_source_files,
)
from grpclib import GRPCError, Status

from parser_service.code_search import PatternError, collect_matches, compile_pattern
from parser_service.parsers.c_parser import CParser
from parser_service.parsers.cpp_parser import CppParser
from parser_service.parsers.csharp_parser import CSharpParser
from parser_service.parsers.java_parser import JavaParser
from parser_service.parsers.kotlin_parser import KotlinParser
from parser_service.parsers.php_parser import PHPParser
from parser_service.parsers.python_parser import PythonParser
from parser_service.parsers.rust_parser import RustParser
from parser_service.parsers.treesitter import TreeSitterParser
from parser_service.parsers.ts_parser import TypeScriptParser

logger = logging.getLogger(__name__)


_PROJECTS_ROOT = Path("/projects")
# Forge-cloned projects live under ``/clones/<project-uuid>/...`` —
# orchestrator writes them there (T2.5.b, ADR-024) and parser-service
# mounts the volume read-only.  The path-traversal guard below has to
# allow both roots; without ``/clones`` the EntityDetailPanel source
# preview returns an empty snippet for every file in a forge project.
_CLONES_ROOT = Path("/clones")
_ALLOWED_FILE_ROOTS: tuple[Path, ...] = (_PROJECTS_ROOT, _CLONES_ROOT)
# Absolute ceiling for one snippet.  It is a resource guard, not a display
# choice: a caller that asks for a whole entity gets the whole entity, but a
# generated 100K-line file must not become a 4 MB gRPC message.  Whoever hits
# it learns it did — ``total_lines`` still reports the real extent.
_MAX_SNIPPET_LINES = 5000
# The gateway caps ``q`` at 200 chars, but parser-service is its own trust
# boundary — a direct gRPC caller must not feed the regex engine an
# arbitrarily long pattern (ReDoS hardening).
_MAX_PATTERN_CHARS = 512


def _is_allowed_file_path(resolved: Path) -> bool:
    """Return True iff ``resolved`` is inside one of the read-only mounts.

    Encapsulates the sandbox check so ``read_source_snippet`` and
    ``code_search`` stay in sync — every new mount goes in
    ``_ALLOWED_FILE_ROOTS`` and the guard updates everywhere at once.
    """
    return any(
        resolved.is_relative_to(root.resolve()) for root in _ALLOWED_FILE_ROOTS
    )


def _readable_source(project_path: Path, file_path: str) -> Path:
    """The file a snippet is read from, or a ``GRPCError`` naming why there is none to read.

    Both refusals are client-fault statuses — the path or the disk, not this service — so a project
    whose files moved never counts against a caller's breaker on this channel.
    """
    try:
        resolved = (project_path / file_path).resolve()
    except (OSError, ValueError) as exc:
        raise GRPCError(Status.INVALID_ARGUMENT, f"{file_path} is not a readable path: {exc}") from exc
    if not _is_allowed_file_path(resolved):
        roots = ", ".join(str(root) for root in _ALLOWED_FILE_ROOTS)
        raise GRPCError(
            Status.PERMISSION_DENIED,
            f"{resolved} is outside the directories parser-service may read ({roots})",
        )
    if not resolved.is_file():
        raise GRPCError(
            Status.NOT_FOUND,
            f"{file_path} is not on disk in {project_path} — it was moved or deleted "
            "since the project was analysed",
        )
    return resolved


class ParserServiceImpl(ParserServiceBase):
    """gRPC implementation of ParserService (betterproto/grpclib)."""

    def __init__(self) -> None:
        self._parsers: dict[str, TreeSitterParser] = {
            "python": PythonParser(),
            "php": PHPParser(),
            "typescript": TypeScriptParser(),
            "javascript": TypeScriptParser(),
            "csharp": CSharpParser(),
            "cpp": CppParser(),
            "c": CParser(),
            "java": JavaParser(),
            "kotlin": KotlinParser(),
            "rust": RustParser(),
        }

    def _get_parser(self, language: str) -> TreeSitterParser:
        parser = self._parsers.get(language.lower())
        if parser is None:
            raise ValueError(f"Unsupported language: {language}")
        return parser

    async def parse_file(
        self, parse_file_request: ParseFileRequest
    ) -> ParseFileResponse:
        """Parse a single file."""
        req = parse_file_request
        parser = self._get_parser(req.language)
        source = Path(req.file_path).read_bytes()
        tree = parser.parse_file(source, tree_sitter_grammar(Path(req.file_path).suffix, req.language))
        raw_nodes = parser.extract_nodes(tree)

        nodes = [
            AstNode(
                fqn=Fqn(value=n.get("fqn", "")),
                kind=n.get("kind", ""),
                name=n.get("name", ""),
                file_path=req.file_path,
                start_line=n.get("start_line", 0),
                end_line=n.get("end_line", 0),
                properties={
                    k: str(v) for k, v in n.items()
                    if k not in ("fqn", "kind", "name", "start_line", "end_line")
                },
            )
            for n in raw_nodes
        ]

        return ParseFileResponse(
            fqn=Fqn(value=req.file_path),
            nodes=nodes,
            edges=[],
        )

    async def parse_project(
        self, parse_project_request: ParseProjectRequest
    ) -> AsyncIterator[ParseProjectResponse]:
        """Server-streaming: parse project, yield per file."""
        req = parse_project_request
        project_path = Path(req.project_path)

        languages = list(req.languages)
        if not languages:
            languages = detect_languages(project_path)
            logger.info("Auto-detected languages for %s: %s", project_path, languages)

        # Per-project extension map assigns ambiguous extensions (e.g. .h) to a
        # single language so headers are parsed by exactly one parser.
        ext_map = resolve_language_extensions(project_path)

        for raw_lang in languages:
            lang = raw_lang.lower()
            parser = self._parsers.get(lang)
            if parser is None:
                logger.warning("No parser for language: %s", raw_lang)
                continue

            exts = ext_map.get(lang, [f".{lang}"])
            files: list[Path] = []
            seen: set[Path] = set()
            for suffix in exts:
                for f in walk_source_files(project_path, suffix):
                    if f not in seen:
                        seen.add(f)
                        files.append(f)
            files.sort()
            logger.info(
                "Found %d %s files in %s (after .gitignore filtering)",
                len(files), exts, project_path,
            )

            for fp in files:
                if not fp.is_file():
                    continue
                try:
                    source = fp.read_bytes()
                    tree = parser.parse_file(source, tree_sitter_grammar(fp.suffix, lang))
                    raw_nodes = parser.extract_nodes(tree)
                    yield ParseProjectResponse(
                        file_path=str(fp),
                        status=ParseStatus.PARSED,
                        nodes_count=len(raw_nodes),
                    )
                except Exception as exc:
                    logger.error("Failed to parse %s: %s", fp, exc)
                    yield ParseProjectResponse(
                        file_path=str(fp),
                        status=ParseStatus.FAILED,
                        error_message=str(exc),
                    )

    async def read_source_snippet(
        self, read_source_snippet_request: ReadSourceSnippetRequest,
    ) -> ReadSourceSnippetResponse:
        """Read a source code snippet from the project filesystem.

        A snippet that cannot be read is refused with a status and a sentence naming why — never an
        empty success, which only an empty file may answer. Every refusal here is a client-fault
        status (a file's state, not this service failing), so it does not count against a caller's
        breaker on this channel.
        """
        req = read_source_snippet_request
        resolved = _readable_source(Path(req.project_path), req.file_path)
        try:
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.exception("Failed to read snippet from %s", resolved)
            raise GRPCError(
                Status.FAILED_PRECONDITION, f"{req.file_path} could not be read: {exc}",
            ) from exc
        lines = text.splitlines()
        sl = max(0, req.start_line - 1)
        if sl and sl >= len(lines):
            raise GRPCError(
                Status.FAILED_PRECONDITION,
                f"{req.file_path} has {len(lines)} lines, and the entity starts at line "
                f"{req.start_line} — the file changed since the project was analysed",
            )
        available = lines[sl:]
        # ``loc`` bounds the entity (end_line - start_line + 1); with no loc the entity runs to the
        # end of the file (a File node). That extent is the honest total — it is reported even when
        # the caller's cap trims what is returned.
        extent = min(req.loc, len(available)) if req.loc > 0 else len(available)
        # ``max_lines`` is the caller's hard cap (MCP snippet_lines contract, M8). 0 means "no cap
        # of my own" — then only the entity and the resource ceiling bound the read.
        cap = req.max_lines if req.max_lines > 0 else extent
        snippet_lines = available[: min(extent, cap, _MAX_SNIPPET_LINES)]
        return ReadSourceSnippetResponse(
            content="\n".join(snippet_lines),
            lines_returned=len(snippet_lines),
            total_lines=extent,
        )

    async def code_search(
        self, code_search_request: CodeSearchRequest,
    ) -> CodeSearchResponse:
        """Grep-like text search across project files.

        Validates that ``project_path`` is inside ``/projects``, then runs
        the synchronous walker in a worker thread so the gRPC event loop
        stays responsive even for wide globs on large projects (this is
        the bug that froze api-gateway on 2026-04-30).
        """
        req = code_search_request

        try:
            resolved = Path(req.project_path).resolve()
            if not _is_allowed_file_path(resolved):
                logger.warning(
                    "code_search rejected path outside %s: %s",
                    [str(r) for r in _ALLOWED_FILE_ROOTS],
                    req.project_path,
                )
                return CodeSearchResponse()
        except (OSError, ValueError):
            return CodeSearchResponse()

        if not resolved.is_dir():
            return CodeSearchResponse()

        if not req.pattern:
            return CodeSearchResponse()

        if len(req.pattern) > _MAX_PATTERN_CHARS:
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                f"pattern too long ({len(req.pattern)} > {_MAX_PATTERN_CHARS} chars)",
            )

        try:
            compiled = compile_pattern(
                req.pattern, is_regex=req.regex, case_mode=req.case_mode,
            )
        except PatternError as exc:
            raise GRPCError(
                Status.INVALID_ARGUMENT, f"invalid regex: {exc}",
            ) from exc

        glob = req.glob or "*.py"
        limit = req.limit if req.limit > 0 else 50
        context_lines = max(0, min(int(req.context_lines), 5))
        max_matches_per_file = max(0, int(req.max_matches_per_file))

        started = time.monotonic()
        try:
            result = await asyncio.to_thread(
                collect_matches,
                resolved, compiled, glob, limit, context_lines, max_matches_per_file,
            )
        except TimeoutError as exc:
            # ReDoS guard tripped: one pattern evaluation blew its per-call
            # budget. Retrying cannot help — the pattern itself is the
            # problem, so classify as a client fault.
            logger.warning(
                "code_search pattern evaluation timed out: project=%s pattern=%r",
                resolved, req.pattern,
            )
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                "pattern evaluation timed out (catastrophic backtracking?) — "
                "simplify the regex",
            ) from exc
        elapsed = time.monotonic() - started

        if result.truncated and result.reason in {"max_files", "max_bytes", "max_walltime"}:
            logger.warning(
                "code_search hit %s cap: project=%s glob=%r matches=%d elapsed=%.2fs",
                result.reason, resolved, glob, len(result.matches), elapsed,
            )

        return CodeSearchResponse(
            matches=[
                CodeSearchMatch(
                    file_path=m.file_path,
                    line_number=m.line_number,
                    line_content=m.line_content,
                    context=list(m.context),
                )
                for m in result.matches
            ],
            truncated=result.truncated,
            truncation_reason=result.reason,
            capped_files=[
                CodeSearchFileCap(
                    file_path=c.file_path,
                    total_matches=c.total_matches,
                    shown_matches=c.shown_matches,
                )
                for c in result.capped_files
            ],
        )
