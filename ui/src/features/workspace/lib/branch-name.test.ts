import { describe, expect, it } from 'vitest'

import { sanitizeBranchName } from './branch-name'

describe('sanitizeBranchName', () => {
  it.each([
    // The common case: a well-formed model answer survives untouched.
    ['feature/add-oauth-login', 'feature/add-oauth-login'],
    // Mixed case + spaces + punctuation from a sloppy model line.
    ['Feature/Add OAuth Login!', 'feature/add-oauth-login'],
    // Underscores are not git-friendly here — become hyphens.
    ['feature/add_oauth_login', 'feature/add-oauth-login'],
    // Wrapping code fence left over from model output.
    ['```\nfeature/add-oauth-login\n```', 'feature/add-oauth-login'],
    ['```text\nfeature/add-oauth-login\n```', 'feature/add-oauth-login'],
    ['```feature/add-oauth-login```', 'feature/add-oauth-login'],
    // Unclosed fence header clings to the line — strip it too.
    ['```text feature/add-oauth-login', 'feature/add-oauth-login'],
    // Multi-line output: only the first line counts.
    ['feature/x\nRationale: short.', 'feature/x'],
    // Separator runs collapse.
    ['feature//add--oauth', 'feature/add-oauth'],
    // Leading/trailing separators and dots trim away.
    ['/feature/x/', 'feature/x'],
    ['-feature/x-', 'feature/x'],
    ['.feature/x.', 'feature/x'],
    // '..' is invalid in a git ref.
    ['feature/a..b', 'feature/a.b'],
    // Trailing ".lock" would make git treat the ref as locked.
    ['feature/x.lock', 'feature/x'],
    // Illegal ref characters become hyphens.
    ['feature/a~b^c:d?e*f[g]h', 'feature/a-b-c-d-e-f-g-h'],
    // Pure garbage sanitizes to empty — the dialog gate then blocks it.
    ['***', ''],
    ['', ''],
    ['   ', ''],
  ])('sanitizes %j to %j', (input, expected) => {
    expect(sanitizeBranchName(input)).toBe(expected)
  })

  it('caps the length without leaving a dangling separator', () => {
    const long = `feature/${'word-'.repeat(30)}`
    const out = sanitizeBranchName(long)
    expect(out.length).toBeLessThanOrEqual(60)
    expect(out).not.toMatch(/[-/.]$/)
    expect(out.startsWith('feature/')).toBe(true)
  })
})
