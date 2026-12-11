// --------------------------------------------------------------------------- #
// parse-precommit-output — turn raw lint/test output into structured Problem   #
// rows for the CommitBottomBar pre-commit summary (T8.2.d.2.e).                #
//                                                                             #
// Generic ``path:line:col: message`` parser (ESLint compact, gcc/clang, many  #
// linters, tsc-pretty=false). Column is optional (``path:line: message``).    #
// Lines that don't match are NOT problems — the full raw output is always     #
// kept separately for the collapsible tail, so nothing is lost when a tool's  #
// format isn't recognised.                                                    #
// --------------------------------------------------------------------------- #


export interface Problem {
  /** File path as the tool reported it (repo-relative or absolute). */
  file: string
  /** 1-based line number. */
  line: number
  /** 1-based column, or null when the tool didn't report one. */
  col: number | null
  /** The message text after the location prefix. */
  message: string
}


// Three grammars, handled in a single stateful pass:
//
//  1. ``<file>:<line>[:<col>]: <message>`` — eslint-compact, gcc/clang, ruff,
//     flake8, most Unix linters. col optional. (self-contained: file in line)
//  2. ``<file>(<line>[,<col>]): <message>`` — the TypeScript compiler (``tsc``)
//     and MSVC. (self-contained)
//  3. ESLint DEFAULT "stylish": a bare file-path HEADER line, then indented
//     ``<line>:<col>  <level>  <message>  <ruleId>`` rows that inherit the
//     header's file. Requires the stateful ``currentFile`` carry (T8.2.d.2.e.followup).
const _COLON_RE = /^(.+?):(\d+)(?::(\d+))?:\s+(.*\S)\s*$/
const _PAREN_RE = /^(.+?)\((\d+)(?:,(\d+))?\):\s+(.*\S)\s*$/
// Stylish row: ``<line>:<col>  error|warning  <message>[  <ruleId>]`` (already
// trimmed of its leading indent). The ruleId (trailing token after a 2+-space
// gap) is stripped from the message in code.
const _STYLISH_ROW_RE = /^(\d+):(\d+)\s+(?:error|warning)\s+(.+)$/
// ESLint summary footer: ``✖ 3 problems (2 errors, 1 warning)`` (the symbol is
// optional across versions). Ignored — never a file header.
const _SUMMARY_RE = /^[✖✗x]?\s*\d+\s+problems?\b/i


/**
 * Parse problem rows out of raw lint/test output (T8.2.d.2.e + followup).
 *
 * Single stateful pass: self-contained ``path:line:col:`` / ``file(line,col):``
 * lines emit a problem directly; ESLint-stylish indented rows attach to the
 * most recent bare file-path header. The ``✖ N problems`` summary and blank
 * lines are skipped. Any other non-matching line is remembered as a candidate
 * stylish file header (harmless when no rows follow). Unrecognised output
 * yields ``[]`` — the caller surfaces the full raw tail regardless.
 */
export function parseProblems(output: string): Problem[] {
  if (!output || !output.trim()) return []
  const problems: Problem[] = []
  let currentFile = ''
  for (const rawLine of output.split('\n')) {
    const line = rawLine.trim()
    if (!line) continue

    // 1 + 2 — self-contained location formats (file is in the line).
    const m = _COLON_RE.exec(line) ?? _PAREN_RE.exec(line)
    if (m) {
      problems.push({
        file: m[1],
        line: Number.parseInt(m[2], 10),
        col: m[3] !== undefined ? Number.parseInt(m[3], 10) : null,
        message: m[4],
      })
      continue
    }

    // 3 — ESLint-stylish indented row → inherit the current file header.
    const s = _STYLISH_ROW_RE.exec(line)
    if (s && currentFile) {
      problems.push({
        file: currentFile,
        line: Number.parseInt(s[1], 10),
        col: Number.parseInt(s[2], 10),
        // Strip the trailing ruleId (a single token after a 2+-space gap).
        message: s[3].replace(/\s{2,}\S+$/, '').trim(),
      })
      continue
    }

    // The summary footer is not a file header.
    if (_SUMMARY_RE.test(line)) continue

    // Otherwise: a candidate stylish file-path header (ESLint prints the path
    // on its own line above its rows). Remember it for subsequent rows.
    currentFile = line
  }
  return problems
}


/** Format a problem's location as ``file:line`` or ``file:line:col``. */
export function formatLocation(p: Problem): string {
  return p.col !== null ? `${p.file}:${p.line}:${p.col}` : `${p.file}:${p.line}`
}
