"""Tests for FQN (Fully Qualified Name) value object."""

from __future__ import annotations

import pytest
from ai_council_shared.fqn import FQN, without_entity_suffix


class TestWithoutEntitySuffix:
    """An entity named beside others of its name carries `@` and eight hex digits (node identity)."""

    def test_an_overload_and_a_global_php_name_read_without_their_suffix(self) -> None:
        assert without_entity_suffix("getPet@6a453e6b") == "getPet"
        assert without_entity_suffix("p::php_class/Popup_Picker@1a2b3c4d") == "p::php_class/Popup_Picker"

    def test_text_that_only_looks_like_one_is_kept(self) -> None:
        assert without_entity_suffix("user@example") == "user@example"
        assert without_entity_suffix("a@deadbeef0") == "a@deadbeef0", "nine digits are not a suffix"
        assert without_entity_suffix("a@DEADBEEF") == "a@DEADBEEF", "the suffix is lower-case hex"
        assert without_entity_suffix("p::php_class/Popup_Picker@1a2b3c4d.display") == (
            "p::php_class/Popup_Picker@1a2b3c4d.display"
        ), "only the last segment's suffix"


class TestFQNParsing:
    def test_parse_file_fqn(self):
        fqn = FQN.parse("proj1::file/src/main.py")
        assert fqn.project_id == "proj1"
        assert fqn.layer == "file"
        assert fqn.path == "src/main.py"

    def test_parse_class_fqn(self):
        fqn = FQN.parse("proj1::class/src.utils.MyClass")
        assert fqn.project_id == "proj1"
        assert fqn.layer == "class"
        assert fqn.path == "src.utils.MyClass"

    def test_parse_python_package_fqn(self):
        fqn = FQN.parse("proj1::python_package/src.utils")
        assert fqn.project_id == "proj1"
        assert fqn.layer == "python_package"
        assert fqn.path == "src.utils"

    def test_parse_invalid_fqn_raises(self):
        with pytest.raises(ValueError, match="Invalid FQN format"):
            FQN.parse("invalid")

    def test_parse_no_separator_raises(self):
        with pytest.raises(ValueError, match="Invalid FQN format"):
            FQN.parse("proj1/file/test.py")

    def test_roundtrip(self):
        original = "proj1::file/src/main.py"
        fqn = FQN.parse(original)
        assert str(fqn) == original


class TestFQNFactories:
    def test_for_file(self):
        fqn = FQN.for_file("proj1", "src/main.py")
        assert str(fqn) == "proj1::file/src/main.py"

    def test_for_directory(self):
        fqn = FQN.for_directory("proj1", "src/utils")
        assert str(fqn) == "proj1::directory/src/utils"

    def test_for_class(self):
        fqn = FQN.for_class("proj1", "src.utils", "MyClass")
        assert str(fqn) == "proj1::class/src.utils.MyClass"

    def test_for_function(self):
        fqn = FQN.for_function("proj1", "src.utils", "my_func")
        assert str(fqn) == "proj1::function/src.utils.my_func"

    def test_for_python_package(self):
        fqn = FQN.for_python_package("proj1", "src.utils")
        assert str(fqn) == "proj1::python_package/src.utils"

    def test_for_php_namespace(self):
        fqn = FQN.for_php_namespace("proj1", "App\\Domain")
        assert str(fqn) == "proj1::php_namespace/App\\Domain"

    def test_for_ts_package(self):
        fqn = FQN.for_ts_package("proj1", "@myapp/core")
        assert str(fqn) == "proj1::ts_package/@myapp/core"


class TestFQNProperties:
    def test_frozen(self):
        fqn = FQN(project_id="p", layer="file", path="test.py")
        with pytest.raises(AttributeError):
            fqn.project_id = "other"  # type: ignore[misc]

    def test_equality(self):
        fqn1 = FQN.parse("proj1::file/test.py")
        fqn2 = FQN.parse("proj1::file/test.py")
        assert fqn1 == fqn2

    def test_hash(self):
        fqn1 = FQN.parse("proj1::file/test.py")
        fqn2 = FQN.parse("proj1::file/test.py")
        assert hash(fqn1) == hash(fqn2)
        assert len({fqn1, fqn2}) == 1
