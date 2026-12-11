import { describe, expect, it } from 'vitest'
import { resolvePrecommitConfig } from './precommit-config'


describe('resolvePrecommitConfig', () => {
  it('falls back to project defaults when the task has no override', () => {
    const r = resolvePrecommitConfig(undefined, {
      lint_command: 'make lint',
      test_command: 'pytest',
    })
    expect(r.lintCommand).toBe('make lint')
    expect(r.testCommand).toBe('pytest')
    expect(r.runTests).toBe(false)
  })

  it('task override wins over the project default', () => {
    const r = resolvePrecommitConfig(
      { lint_command: 'npm run lint' },
      { lint_command: 'make lint', test_command: 'pytest' },
    )
    expect(r.lintCommand).toBe('npm run lint')
    // test_command not overridden → project default still applies.
    expect(r.testCommand).toBe('pytest')
  })

  it('treats an empty/whitespace task value as absent (falls back)', () => {
    const r = resolvePrecommitConfig(
      { lint_command: '   ' },
      { lint_command: 'make lint' },
    )
    expect(r.lintCommand).toBe('make lint')
  })

  it('returns empty strings when neither task nor project sets a command', () => {
    const r = resolvePrecommitConfig(undefined, undefined)
    expect(r.lintCommand).toBe('')
    expect(r.testCommand).toBe('')
    expect(r.runTests).toBe(false)
  })

  it('runTests reflects the task toggle (task-only, no project fallback)', () => {
    expect(resolvePrecommitConfig({ run_tests: true }, undefined).runTests).toBe(true)
    expect(resolvePrecommitConfig({ run_tests: false }, undefined).runTests).toBe(false)
  })

  it('trims the resolved command', () => {
    const r = resolvePrecommitConfig({ lint_command: '  make lint  ' }, undefined)
    expect(r.lintCommand).toBe('make lint')
  })
})
