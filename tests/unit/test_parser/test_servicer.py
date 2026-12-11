"""Tests for parser-service servicer — language auto-detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from parser_service.servicer import ParserServiceImpl


class TestParseProjectAutoDetect:
    """parse_project should auto-detect languages when none are specified."""

    @pytest.mark.asyncio
    async def test_empty_languages_triggers_auto_detect(self, tmp_path: Path) -> None:
        """When languages=[], detect_languages() should be called."""
        py_file = tmp_path / "main.py"
        py_file.write_text("x = 1\n")

        req = MagicMock()
        req.languages = []
        req.project_path = str(tmp_path)

        servicer = ParserServiceImpl()

        with patch(
            "parser_service.servicer.detect_languages",
            return_value=["python"],
        ) as mock_detect:
            responses = [resp async for resp in servicer.parse_project(req)]

        mock_detect.assert_called_once_with(tmp_path)
        assert len(responses) == 1
        assert responses[0].file_path == str(py_file)

    @pytest.mark.asyncio
    async def test_explicit_languages_skips_auto_detect(self, tmp_path: Path) -> None:
        """When languages are provided, detect_languages() should NOT be called."""
        py_file = tmp_path / "main.py"
        py_file.write_text("x = 1\n")

        req = MagicMock()
        req.languages = ["python"]
        req.project_path = str(tmp_path)

        servicer = ParserServiceImpl()

        with patch(
            "parser_service.servicer.detect_languages",
        ) as mock_detect:
            responses = [resp async for resp in servicer.parse_project(req)]

        mock_detect.assert_not_called()
        assert len(responses) == 1

    @pytest.mark.asyncio
    async def test_no_supported_languages_yields_nothing(self, tmp_path: Path) -> None:
        """When auto-detect finds no supported languages, yield nothing."""
        (tmp_path / "data.csv").write_text("a,b,c\n")

        req = MagicMock()
        req.languages = []
        req.project_path = str(tmp_path)

        servicer = ParserServiceImpl()

        with patch(
            "parser_service.servicer.detect_languages",
            return_value=[],
        ):
            responses = [resp async for resp in servicer.parse_project(req)]

        assert responses == []


_TSX = """import { useState } from "react";

const MobileLink = ({ title, onClick }: { title: string; onClick: () => void }) => {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Dropdown popperProps={{ position: "right" }} onOpenChange={(isOpen) => setOpen(isOpen)} isOpen={open}>
        <DropdownItem onClick={onClick}>{title}</DropdownItem>
      </Dropdown>
    </>
  );
};

export const SigningIn = () => {
  const toggle = () => undefined;
  return <MobileLink title="x" onClick={toggle} />;
};
"""
"""The shape of Keycloak's `account-security/SigningIn.tsx`: the plain TypeScript grammar loses the
export that follows the fragment."""


class TestTsxIsParsedWithTheJsxGrammar:
    """A `.tsx` file is read by the grammar `file_discovery.tree_sitter_grammar` names, not by the
    language's own: the plain TypeScript grammar loses what follows the first JSX (2026-09-23)."""

    @staticmethod
    def _nodes(grammar: str) -> int:
        from parser_service.parsers.ts_parser import TypeScriptParser  # noqa: PLC0415

        parser = TypeScriptParser()
        return len(parser.extract_nodes(parser.parse_file(_TSX.encode(), grammar)))

    @pytest.mark.asyncio
    async def test_parse_project_counts_the_nodes_of_the_right_tree(self, tmp_path: Path) -> None:
        (tmp_path / "Page.tsx").write_text(_TSX)
        req = MagicMock()
        req.languages = ["typescript"]
        req.project_path = str(tmp_path)

        (response,) = [resp async for resp in ParserServiceImpl().parse_project(req)]

        assert self._nodes("tsx") != self._nodes("typescript"), "control: the grammar changes the answer"
        assert response.nodes_count == self._nodes("tsx")

    @pytest.mark.asyncio
    async def test_parse_file_reads_the_file_it_is_given_by_its_suffix(self, tmp_path: Path) -> None:
        page = tmp_path / "Page.tsx"
        page.write_text(_TSX)
        req = MagicMock()
        req.file_path = str(page)
        req.language = "typescript"

        response = await ParserServiceImpl().parse_file(req)

        assert len(response.nodes) == self._nodes("tsx")
