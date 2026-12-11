import { describe, expect, it } from 'vitest'
import { isCouncilHookNotice } from './council-hook-notice'


// The shapes below are copied from what the hooks print (`refusal::notice` in council-hooks/src/refusal.rs) as the
// client hands it on: `PreToolUse:<Tool> hook error: ` followed by the hook's text.
const DELIVERY = [
  'PreToolUse:Read hook error: [AI Council hook notice — not Read output]',
  'This message was produced by the AI Council "deliver-to-agent" PreToolUse hook',
  'installed on this machine (script: /home/u/.claude/hooks/ai-council-bin/council-hooks; registered in this client\'s',
  '',
  'Read was not run yet — this session is receiving the project rulebook in full first.',
].join('\n')

const GATE = [
  'PreToolUse:Grep hook error: [AI Council hook notice — not Grep output]',
  'Produced by the AI Council "kb-gate" PreToolUse hook installed on this machine',
  '(script: /home/u/.claude/hooks/ai-council-conventions/kb-gate.sh). The hook, not Grep, generated everything below.',
  '',
  'BLOCKED by the AI Council KB-first gate.',
].join('\n')


describe('isCouncilHookNotice', () => {
  it('recognises the rulebook hand-over of deliver-to-agent', () => {
    expect(isCouncilHookNotice(true, DELIVERY)).toBe(true)
  })

  it('recognises the KB-first gate', () => {
    expect(isCouncilHookNotice(true, GATE)).toBe(true)
  })

  it('recognises the header without the client prefix (clients before 2.1.277)', () => {
    expect(isCouncilHookNotice(true, DELIVERY.replace(/^PreToolUse:Read hook error: /, ''))).toBe(true)
  })

  it('tolerates leading whitespace, as the hooks own reader does', () => {
    expect(isCouncilHookNotice(true, `\n  ${DELIVERY}`)).toBe(true)
  })

  it('is not a notice when the client did not report an error', () => {
    // A successful tool output that merely prints the header (a grep over the hook log).
    expect(isCouncilHookNotice(false, DELIVERY)).toBe(false)
  })

  it('leaves a real tool failure an error', () => {
    expect(isCouncilHookNotice(true, 'Exit code 1\nENOENT: no such file')).toBe(false)
  })

  it('leaves another hook refusal an error', () => {
    expect(isCouncilHookNotice(true, 'PreToolUse:Bash hook error: blocked by policy')).toBe(false)
  })

  it('does not count the header quoted somewhere inside an error', () => {
    expect(isCouncilHookNotice(true, 'Error: grep output\n[AI Council hook notice — not Read output]')).toBe(false)
  })
})
