// Prism language resolution, kept out of SyntaxHighlight.tsx so that file
// exports only its component (Fast Refresh) and so callers that just need a
// language id don't pull in the prism grammar side-effect imports.

/** Map file extensions / entity hints to Prism language identifiers. */
const LANG_MAP: Record<string, string> = {
  php: 'php',
  py: 'python',
  ts: 'typescript',
  tsx: 'tsx',
  js: 'javascript',
  jsx: 'jsx',
  cs: 'csharp',
  csharp: 'csharp',
  cpp: 'cpp',
  cc: 'cpp',
  cxx: 'cpp',
  'c++': 'cpp',
  hpp: 'cpp',
  hh: 'cpp',
  hxx: 'cpp',
  c: 'c',
  h: 'cpp',
  json: 'json',
  sql: 'sql',
  css: 'css',
  scss: 'css',
  html: 'markup',
  xml: 'markup',
  yaml: 'yaml',
  yml: 'yaml',
  sh: 'bash',
  bash: 'bash',
  md: 'markdown',
  go: 'go',
  rs: 'rust',
  java: 'java',
  kt: 'kotlin',
  kts: 'kotlin',
  rb: 'ruby',
}

/**
 * The Prism language a file's extension implies, or `null` when it implies none.
 *
 * `null` rather than a default: a caller showing a stranger's file (a review
 * excerpt) must be able to fall back to plain text instead of colouring it as PHP.
 */
export function languageOfPath(filePath: string): string | null {
  const name = filePath.split('/').pop() ?? ''
  const dot = name.lastIndexOf('.')
  if (dot <= 0) return null
  return LANG_MAP[name.slice(dot + 1).toLowerCase()] ?? null
}

/**
 * The Prism language an FQN's layer names, by the markers its writer puts in it. Checked in this
 * order and the first hit wins: a marker is a substring, and an entity's own name may carry another
 * language's (`p::python_function/a.ts_util`), so the order is part of the answer.
 */
const FQN_LANGUAGES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ['php', ['php_']],
  ['python', ['python_', 'PythonModule']],
  ['typescript', ['ts_', 'TSModule']],
  ['csharp', ['csharp_', 'CSharp']],
  ['cpp', ['cpp_', 'Cpp']],
  ['c', ['c_class', 'c_function', 'c_file']],
  ['java', ['java_', 'Java']],
  ['kotlin', ['kotlin_', 'Kotlin']],
  ['rust', ['rust_', 'Rust']],
]

/** Resolve a Prism language from a file path or FQN. */
export function resolveLanguage(filePath?: string | null, fqn?: string | null): string {
  if (filePath) {
    const language = languageOfPath(filePath)
    if (language) return language
  }
  if (fqn) {
    const hit = FQN_LANGUAGES.find(([, markers]) => markers.some((marker) => fqn.includes(marker)))
    if (hit) return hit[0]
  }
  return 'php' // project default
}
