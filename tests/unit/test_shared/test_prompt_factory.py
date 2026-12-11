"""Tests for the shared PromptFactory (ai_council_shared.prompts).

Covers:
- Loading from a defaults_path, in both value shapes (mapping with `template`, plain string)
- Rendering, raw text, missing template errors
- Unloadable packaged templates raise instead of yielding an empty factory
- No override file is read — the factory's stated blind spot, held as a property
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from ai_council_shared.prompts import PromptFactory

_DEFAULTS_CONTENT = {
    "greeting": {
        "description": "A simple greeting template",
        "template": "Hello, {{ name }}! You have {{ count }} items.",
    },
    "farewell": "Goodbye, {{ name }}.",
}


def _write_yaml(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.dump(data, f)


@pytest.fixture()
def defaults_yml(tmp_path: Path) -> Path:
    p = tmp_path / "defaults.yml"
    _write_yaml(p, _DEFAULTS_CONTENT)
    return p


@pytest.fixture()
def factory(defaults_yml: Path) -> PromptFactory:
    return PromptFactory(defaults_path=defaults_yml)


class TestLoadingAndRendering:
    def test_template_names_are_sorted(self, factory: PromptFactory) -> None:
        assert factory.template_names() == ["farewell", "greeting"]

    def test_has_template(self, factory: PromptFactory) -> None:
        assert factory.has_template("greeting")
        assert not factory.has_template("nonexistent")

    def test_render_mapping_template(self, factory: PromptFactory) -> None:
        assert factory.render("greeting", name="Alice", count=5) == (
            "Hello, Alice! You have 5 items."
        )

    def test_render_plain_string_template(self, factory: PromptFactory) -> None:
        assert factory.render("farewell", name="Bob") == "Goodbye, Bob."

    def test_name_is_positional_only(self, factory: PromptFactory) -> None:
        """A template variable called `name` must not collide with the template's name."""
        assert factory.render("farewell", name="name") == "Goodbye, name."

    def test_get_raw_returns_unrendered_template(self, factory: PromptFactory) -> None:
        assert factory.get_raw("greeting") == "Hello, {{ name }}! You have {{ count }} items."


class TestErrorHandling:
    def test_missing_template_raises(self, factory: PromptFactory) -> None:
        with pytest.raises(KeyError, match="not found"):
            factory.render("does_not_exist")
        with pytest.raises(KeyError, match="not found"):
            factory.get_raw("does_not_exist")

    def test_undefined_variable_renders_empty(self, factory: PromptFactory) -> None:
        """Undefined Jinja2 vars render as empty string (graceful)."""
        assert "Hello, !" in factory.render("greeting")

    def test_bad_defaults_yaml_raises(self, tmp_path: Path) -> None:
        """Unloadable PACKAGED templates must raise, not yield an empty factory.

        `template_names() == []` would mean every caller renders an empty string, so the Stop
        checkpoint would arrive BLANK for ever with nothing saying why (AF-351).
        """
        bad = tmp_path / "bad.yml"
        bad.write_text(": invalid: [[[")

        with pytest.raises(RuntimeError, match="packaged prompt templates"):
            PromptFactory(defaults_path=bad)

    def test_non_dict_defaults_raises(self, tmp_path: Path) -> None:
        """Valid YAML of the wrong shape: a list loads fine and has no template names."""
        yml = tmp_path / "list.yml"
        yml.write_text("- item1\n- item2\n")

        with pytest.raises(RuntimeError, match="not a mapping"):
            PromptFactory(defaults_path=yml)

    def test_an_entry_with_no_template_text_raises(self, tmp_path: Path) -> None:
        """The same rule one level down: a name that renders nothing is a broken file."""
        yml = tmp_path / "hollow.yml"
        _write_yaml(yml, {"empty": {"description": "no body"}})

        with pytest.raises(RuntimeError, match="'empty'.*no template text"):
            PromptFactory(defaults_path=yml)


class TestNoOverrideIsRead:
    def test_a_file_in_the_old_user_override_place_changes_nothing(
        self, defaults_yml: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The loader used to merge `~/.ai-council/prompt_templates/<name>.yml` over the defaults.

        That level could never load where templates render, and the docstring now says the
        factory reads no override; this holds it. The control is the same file content placed as
        the defaults, which the factory DOES read.
        """
        home = tmp_path / "home"
        _write_yaml(
            home / ".ai-council" / "prompt_templates" / "defaults.yml",
            {"greeting": "Overridden {{ name }}"},
        )
        monkeypatch.setenv("HOME", str(home))

        assert PromptFactory(defaults_path=defaults_yml).render("greeting", name="A", count=1) == (
            "Hello, A! You have 1 items."
        )

        control = tmp_path / "control.yml"
        _write_yaml(control, {"greeting": "Overridden {{ name }}"})
        assert PromptFactory(defaults_path=control).render("greeting", name="A") == "Overridden A"
