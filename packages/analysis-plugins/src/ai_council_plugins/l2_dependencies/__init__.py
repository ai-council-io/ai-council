"""L2 Dependencies analysis plugins."""

from ai_council_plugins.l2_dependencies.c import CDependencyPlugin
from ai_council_plugins.l2_dependencies.cpp import CppDependencyPlugin
from ai_council_plugins.l2_dependencies.csharp import CSharpDependencyPlugin
from ai_council_plugins.l2_dependencies.java import JavaDependencyPlugin
from ai_council_plugins.l2_dependencies.kotlin import KotlinDependencyPlugin
from ai_council_plugins.l2_dependencies.php import PHPDependencyPlugin
from ai_council_plugins.l2_dependencies.python import PythonDependencyPlugin
from ai_council_plugins.l2_dependencies.rust import RustDependencyPlugin
from ai_council_plugins.l2_dependencies.typescript import TypeScriptDependencyPlugin

__all__ = [
    "CDependencyPlugin",
    "CSharpDependencyPlugin",
    "CppDependencyPlugin",
    "JavaDependencyPlugin",
    "KotlinDependencyPlugin",
    "PHPDependencyPlugin",
    "PythonDependencyPlugin",
    "RustDependencyPlugin",
    "TypeScriptDependencyPlugin",
]
