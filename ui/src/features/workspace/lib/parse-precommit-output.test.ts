import { describe, expect, it } from 'vitest'
import { formatLocation, parseProblems } from './parse-precommit-output'


describe('parseProblems', () => {
  it('parses path:line:col: message (eslint/gcc style)', () => {
    const out = [
      'src/app.ts:12:5: Missing semicolon',
      'src/util.ts:3:1: Unexpected console statement',
    ].join('\n')
    const problems = parseProblems(out)
    expect(problems).toEqual([
      { file: 'src/app.ts', line: 12, col: 5, message: 'Missing semicolon' },
      { file: 'src/util.ts', line: 3, col: 1, message: 'Unexpected console statement' },
    ])
  })

  it('parses path:line: message (column optional)', () => {
    const problems = parseProblems('lib/x.py:42: E501 line too long')
    expect(problems).toEqual([
      { file: 'lib/x.py', line: 42, col: null, message: 'E501 line too long' },
    ])
  })

  it('skips lines that do not match (kept only in raw tail)', () => {
    const out = [
      'Running lint…',
      'src/a.ts:1:1: bad',
      '',
      '2 problems (2 errors, 0 warnings)',
    ].join('\n')
    const problems = parseProblems(out)
    expect(problems).toHaveLength(1)
    expect(problems[0].file).toBe('src/a.ts')
  })

  it('parses tsc / MSVC paren format file(line,col): message', () => {
    const out = [
      'src/app.ts(12,5): error TS1005: ; expected',
      'src/util.ts(3): error TS6133: declared but never read',
    ].join('\n')
    expect(parseProblems(out)).toEqual([
      { file: 'src/app.ts', line: 12, col: 5, message: 'error TS1005: ; expected' },
      { file: 'src/util.ts', line: 3, col: null, message: 'error TS6133: declared but never read' },
    ])
  })

  it('returns [] for empty / whitespace output', () => {
    expect(parseProblems('')).toEqual([])
    expect(parseProblems('   \n  ')).toEqual([])
  })

  it('does not misparse a plain message with no location', () => {
    expect(parseProblems('All checks passed')).toEqual([])
  })

  it('parses ESLint-stylish (file header + indented rows, ruleId stripped)', () => {
    const out = [
      '/repo/src/app.ts',
      '  12:5   error    Missing semicolon          semi',
      '  3:1    warning  Unexpected console statement  no-console',
      '',
      '/repo/src/util.ts',
      '  7:10  error  \'x\' is assigned but never used  @typescript-eslint/no-unused-vars',
      '',
      '✖ 3 problems (2 errors, 1 warning)',
    ].join('\n')
    expect(parseProblems(out)).toEqual([
      { file: '/repo/src/app.ts', line: 12, col: 5, message: 'Missing semicolon' },
      { file: '/repo/src/app.ts', line: 3, col: 1, message: 'Unexpected console statement' },
      { file: '/repo/src/util.ts', line: 7, col: 10, message: "'x' is assigned but never used" },
    ])
  })

  it('does not treat the ✖ summary line as a file header', () => {
    const out = [
      'app.ts',
      '  1:1  error  bad  rule',
      '✖ 1 problem (1 error, 0 warnings)',
      '  2:2  error  orphan  rule',
    ].join('\n')
    // The second row has no preceding real header (summary is ignored, not a
    // header), so it inherits ``app.ts`` — NOT the summary line.
    const problems = parseProblems(out)
    expect(problems.every((p) => p.file === 'app.ts')).toBe(true)
    expect(problems).toHaveLength(2)
  })

  it('keeps the message intact when a stylish row has no ruleId', () => {
    const out = ['a.ts', '  1:1  error  some message with spaces'].join('\n')
    expect(parseProblems(out)).toEqual([
      { file: 'a.ts', line: 1, col: 1, message: 'some message with spaces' },
    ])
  })

  it('formatLocation renders with and without column', () => {
    expect(formatLocation({ file: 'a.ts', line: 1, col: 2, message: 'x' })).toBe('a.ts:1:2')
    expect(formatLocation({ file: 'a.ts', line: 1, col: null, message: 'x' })).toBe('a.ts:1')
  })
})
