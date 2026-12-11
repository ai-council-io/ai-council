/**
 * The node labels of the two code-grouping families, as the backend registers them in
 * `packages/shared/src/ai_council_shared/graph_labels.py` (`PACKAGE_LABELS`, `MODULE_LABELS`).
 *
 * A label's family cannot be read off its name: Rust's namespace node is `RustModule`, a package.
 * `graph-labels.test.ts` reads the Python registry and fails on any difference, so a language
 * added there is added here in the same change.
 */
export const PACKAGE_LABELS: readonly string[] = [
  'PythonPackage',
  'PHPNamespace',
  'TSPackage',
  'CSharpNamespace',
  'CppNamespace',
  'JavaPackage',
  'KotlinPackage',
  'RustModule',
]

export const MODULE_LABELS: readonly string[] = [
  'PythonModule',
  'TSModule',
  'PHPFile',
  'CSharpFile',
  'CppFile',
  'CFile',
  'JavaFile',
  'KotlinFile',
  'RustFile',
]
