"""FQN (Fully Qualified Name) -- universal identifier across storage backends."""

from __future__ import annotations

import re
from dataclasses import dataclass

ENTITY_SUFFIX_LENGTH = 8
"""Hex digits of the suffix an entity named beside others of its name carries (`without_entity_suffix`)."""
_ENTITY_SUFFIX = re.compile(rf"@[0-9a-f]{{{ENTITY_SUFFIX_LENGTH}}}$")


def without_entity_suffix(text: str) -> str:
    """A name or an fqn without the suffix that tells its entity from others of the same name: an
    overload (`getPet@6a453e6b`, the hash of its parameter types) or a PHP global-namespace declaration
    (`Popup_Picker@1a2b3c4d`, the hash of its file's path) — what a person reads, and where the analysis
    looks for the other declarations of the name. Only the last segment's suffix goes: the method of a
    global PHP class keeps its class's."""
    return _ENTITY_SUFFIX.sub("", text)


@dataclass(frozen=True, slots=True)
class FQN:
    """Fully Qualified Name for identifying entities across Neo4j, Qdrant, and PostgreSQL.

    Format: <project_id>::<layer>/<path>
    Examples:
        proj1::file/src/main.py
        proj1::python_package/src.utils
        proj1::class/src.utils.MyClass
        proj1::function/src.utils.MyClass.my_method
    """

    project_id: str
    layer: str
    path: str

    _PATTERN = re.compile(r"^([^:]+)::([^/]+)/(.+)$")

    @classmethod
    def parse(cls, value: str) -> FQN:
        """Parse a string FQN."""
        match = cls._PATTERN.match(value)
        if not match:
            msg = f"Invalid FQN format: {value!r}. Expected: <project_id>::<layer>/<path>"
            raise ValueError(msg)
        return cls(project_id=match.group(1), layer=match.group(2), path=match.group(3))

    def __str__(self) -> str:
        return f"{self.project_id}::{self.layer}/{self.path}"

    @classmethod
    def for_file(cls, project_id: str, file_path: str) -> FQN:
        return cls(project_id=project_id, layer="file", path=file_path)

    @classmethod
    def for_directory(cls, project_id: str, dir_path: str) -> FQN:
        return cls(project_id=project_id, layer="directory", path=dir_path)

    @classmethod
    def for_class(cls, project_id: str, module_path: str, class_name: str) -> FQN:
        return cls(project_id=project_id, layer="class", path=f"{module_path}.{class_name}")

    @classmethod
    def for_function(cls, project_id: str, module_path: str, func_name: str) -> FQN:
        return cls(project_id=project_id, layer="function", path=f"{module_path}.{func_name}")

    @classmethod
    def for_python_package(cls, project_id: str, package_path: str) -> FQN:
        return cls(project_id=project_id, layer="python_package", path=package_path)

    @classmethod
    def for_php_namespace(cls, project_id: str, namespace: str) -> FQN:
        return cls(project_id=project_id, layer="php_namespace", path=namespace)

    @classmethod
    def for_ts_package(cls, project_id: str, package_name: str) -> FQN:
        return cls(project_id=project_id, layer="ts_package", path=package_name)

    @classmethod
    def for_csharp_namespace(cls, project_id: str, namespace: str) -> FQN:
        return cls(project_id=project_id, layer="csharp_namespace", path=namespace)

    @classmethod
    def for_csharp_file(cls, project_id: str, file_id: str) -> FQN:
        return cls(project_id=project_id, layer="csharp_file", path=file_id)

    @classmethod
    def for_cpp_namespace(cls, project_id: str, namespace: str) -> FQN:
        return cls(project_id=project_id, layer="cpp_namespace", path=namespace)

    @classmethod
    def for_cpp_file(cls, project_id: str, file_id: str) -> FQN:
        return cls(project_id=project_id, layer="cpp_file", path=file_id)

    @classmethod
    def for_c_file(cls, project_id: str, file_id: str) -> FQN:
        return cls(project_id=project_id, layer="c_file", path=file_id)
