"""Tests: every analysis layer must survive running without previous_results.

When a user re-runs a single layer (e.g. `layers=["L8"]`), the runner may
provide pre-loaded results from Neo4j, but those results might be empty or
the metadata might be missing. Each layer MUST handle this gracefully —
either produce degraded results or return an error, but never crash.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.runner import PIPELINE_STEPS, create_plugin_manager


@pytest.fixture()
def python_project(tmp_path: Path) -> tuple[Path, list[Path]]:
    """Create a minimal Python project for analysis."""
    files = {
        "pkg/__init__.py": "",
        "pkg/models.py": (
            "class User:\n"
            "    name: str\n"
            "    def greet(self) -> str:\n"
            "        return f'Hello, {self.name}'\n"
        ),
        "pkg/utils.py": (
            "def helper(x: int) -> int:\n"
            "    return x + 1\n"
        ),
        "pkg/service.py": (
            "from pkg.models import User\n"
            "\n"
            "class UserService:\n"
            "    def get_user(self, user_id: int) -> User:\n"
            "        return User()\n"
        ),
    }
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


# All layers except L1 (which never reads previous_results)
_DOWNSTREAM_LAYERS = [
    (key, display, hook)
    for key, display, hook in PIPELINE_STEPS
    if key != "L1_structure"
]


@pytest.mark.parametrize(
    ("layer_key", "display_name", "hook_name"),
    _DOWNSTREAM_LAYERS,
    ids=[d for _, d, _ in _DOWNSTREAM_LAYERS],
)
class TestLayerIndependence:
    """Each layer must not crash when previous_results is empty."""

    def test_no_crash_with_empty_previous_results(
        self,
        python_project: tuple[Path, list[Path]],
        layer_key: str,
        display_name: str,
        hook_name: str,
    ) -> None:
        project_path, file_list = python_project
        pm = create_plugin_manager()

        context = AnalysisContext(
            project_id="test-proj",
            project_path=project_path,
            language=Language.PYTHON,
            files=file_list,
            previous_results={},
        )

        hook_fn = getattr(pm.hook, hook_name)
        # Must not raise — returning None or AnalysisResult(errors=[...]) is fine
        results = hook_fn(context=context)

        for result in results:
            if result is not None:
                assert isinstance(result, AnalysisResult), (
                    f"Layer {layer_key} returned non-AnalysisResult: {type(result)}"
                )

    def test_no_crash_with_empty_l1_metadata(
        self,
        python_project: tuple[Path, list[Path]],
        layer_key: str,
        display_name: str,
        hook_name: str,
    ) -> None:
        """Simulate L1 loaded from Neo4j — has nodes but empty metadata."""
        project_path, file_list = python_project
        pm = create_plugin_manager()

        # Create a minimal L1-like result with empty metadata (as if pre-loaded)
        fake_l1 = AnalysisResult(
            layer="L1_structure", language=Language.PYTHON, metadata={},
        )

        context = AnalysisContext(
            project_id="test-proj",
            project_path=project_path,
            language=Language.PYTHON,
            files=file_list,
            previous_results={"L1_structure": fake_l1},
        )

        hook_fn = getattr(pm.hook, hook_name)
        results = hook_fn(context=context)

        for result in results:
            if result is not None:
                assert isinstance(result, AnalysisResult)
