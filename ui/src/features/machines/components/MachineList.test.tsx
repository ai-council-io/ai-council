import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

import type { HookMachine, HookMachineAgent, HookMachineFunction } from '../api/use-machines'

let served: string | undefined = 'a'.repeat(64)
vi.mock('../api/use-machines', () => ({ useServedHooksVersion: () => ({ data: served }) }))

import { MachineList } from './MachineList'

/**
 * One rendering of a computer for both readers (HK-D11), answering first whether there is anything
 * to fix (HK-7.11): a computer that reported a problem says it in its own hook's words and comes
 * first; one that stopped reporting is grey and never "working"; an older install says so; each
 * agent is one line with a measure, and what does not fully work opens on request — the technical
 * reasons one click further. Two computers of one person can name the same system, so each row
 * carries the mark of its own random id (defect 5c012fa1).
 */

const FUNCTION_IDS = ['rules', 'file-knowledge', 'knowledge-first', 'checklist', 'doc-reminder', 'reanalysis', 'activity', 'updates']

function functions(states: Record<string, string> = {}): HookMachineFunction[] {
  return FUNCTION_IDS.map((id) => ({
    id, name: `Function ${id}`, what: `It does ${id}.`, state: states[id] ?? 'works',
    why: states[id] ? [`${id} hook: the agent has no way`] : [],
  }))
}

function agent(over: Partial<HookMachineAgent> = {}): HookMachineAgent {
  return {
    id: 'claude-code', name: 'Claude Code', installed: ['hooks', 'mcp', 'skill'],
    missing: ['rules: Council leaves it out'], not_checked_live: [], functions: functions(), ...over,
  }
}

function machine(over: Partial<HookMachine> = {}): HookMachine {
  return {
    machine_id: '6f1c2b9e-1111-4a2b-9c3d-000000000001',
    platform: 'Linux x86_64', os_name: 'Ubuntu 24.04.1 LTS', program: 'linux-x86_64',
    self_update: 'last_run=2026-11-18T08:00:00Z verdict=up-to-date version=abc',
    problems: [], agents: [agent()], council_version: 'a'.repeat(64), fully_working: true,
    built_at: '', working_copy: '', program_stale: false,
    owner_id: 'user-1', owner_name: 'Olga Smirnova', owner_email: 'olga@example.test',
    first_seen_at: '2026-11-17T08:00:00Z', reported_at: '2026-11-18T08:00:00Z',
    silent: false, silent_after_hours: 72,
    ...over,
  }
}

const IVAN = machine({
  machine_id: '6f1c2b9e-1111-4a2b-9c3d-000000000002', platform: 'Linux riscv64', os_name: 'NixOS 24.05',
  program: 'unavailable: there is no build for this platform (Linux riscv64)',
  problems: ['the hook program cannot run on this machine — there is no build for this platform (Linux riscv64).'],
  agents: [agent({ id: 'codex', name: 'Codex CLI', installed: ['mcp', 'skill'], missing: ['hooks: not installed yet'], functions: [] })],
  fully_working: false, owner_name: 'Ivan Petrov', owner_email: 'ivan@example.test',
})

beforeEach(() => {
  served = 'a'.repeat(64)
})

describe('MachineList', () => {
  it('puts a computer that needs attention first and says why in its own words', () => {
    render(<MachineList machines={[machine(), IVAN]} showOwner />)
    const rows = screen.getAllByTestId('machine-row')
    expect(rows[0]).toHaveTextContent('Ivan Petrov')
    expect(within(rows[0]).getByTestId('machine-verdict')).toHaveTextContent('Needs attention')
    expect(rows[0]).toHaveTextContent('there is no build for this platform (Linux riscv64)')
    expect(rows[0]).toHaveAttribute('data-working', 'false')
    expect(within(rows[1]).getByTestId('machine-verdict')).toHaveTextContent('Nothing to fix here')
    expect(rows[1]).not.toHaveTextContent(/fully/)
  })

  it('a computer that stopped reporting is not heard from, never working (defect 8018a9d4)', () => {
    const now = Date.now()
    const quiet = machine({ silent: true, reported_at: new Date(now - 8 * 86_400_000).toISOString() })
    render(<MachineList machines={[quiet, machine({ machine_id: 'other' })]} />)
    const rows = screen.getAllByTestId('machine-row')
    expect(rows[1]).toHaveAttribute('data-tone', 'silent')
    expect(rows[1]).toHaveAttribute('data-working', 'false')
    expect(within(rows[1]).getByTestId('machine-verdict')).toHaveTextContent('Not heard from in 8 days')
    expect(rows[1]).toHaveTextContent('more than 72 hours')
  })

  it('a computer that stopped reporting does not pass its last report off as a problem of today', () => {
    const now = Date.now()
    const stale = machine({
      silent: true,
      reported_at: new Date(now - 9 * 86_400_000).toISOString(),
      problems: ['the session bridge failed its check — the MCP server is not linked to the session.'],
    })
    render(<MachineList machines={[stale]} />)
    const row = screen.getByTestId('machine-row')
    expect(within(row).getByTestId('machine-verdict')).toHaveTextContent('Not heard from in 9 days')
    expect(row).not.toHaveTextContent('Needs attention')
    expect(within(row).getByTestId('machine-last-report')).toHaveTextContent('9 days ago')
    expect(row).toHaveTextContent('the session bridge failed its check')
  })

  it('says how long ago a computer spoke in words, never as a bare date', () => {
    const now = Date.now()
    render(<MachineList machines={[machine({ reported_at: new Date(now - 9 * 86_400_000).toISOString() })]} />)
    const row = screen.getByTestId('machine-row')
    expect(row).toHaveTextContent('reported 9 days ago')
    expect(row).not.toHaveTextContent('reported 12/')
  })

  it('a summary that is a sentence carries no stray list of levels after it', () => {
    const desktop = agent({ id: 'claude-desktop', name: 'Claude Desktop', installed: ['mcp'], missing: ['hooks: the agent has none'], functions: [] })
    render(<MachineList machines={[machine({ agents: [desktop] })]} />)
    const line = screen.getByTestId('machine-agent')
    expect(within(line).queryByTestId('agent-levels')).not.toBeInTheDocument()
  })

  it('CONTROL — an agent measured by functions still names the levels Council put in', () => {
    render(<MachineList machines={[machine()]} />)
    const line = screen.getByTestId('machine-agent')
    expect(within(line).getByTestId('agent-levels')).toHaveTextContent('hooks + tools + skill')
  })

  it('an install older than the one Council hands out says so; a linked one says it does not update', () => {
    served = 'b'.repeat(64)
    render(<MachineList machines={[machine(), machine({ machine_id: 'linked', council_version: '' })]} />)
    const [older, linked] = screen.getAllByTestId('machine-version')
    expect(older).toHaveTextContent('older version')
    expect(linked).toHaveTextContent('does not update itself')
  })

  it('the row names the build of the hook program that computed it, and a build the checkout moved past says so', () => {
    render(
      <MachineList
        machines={[
          machine({ built_at: '2026-12-10T20:27:00Z', working_copy: 'abc1234' }),
          machine({
            machine_id: '6f1c2b9e-1111-4a2b-9c3d-000000000003',
            built_at: '2026-12-08T09:00:00Z',
            working_copy: 'abc1234, with uncommitted changes',
            program_stale: true,
          }),
        ]}
      />,
    )
    const [fresh, stale] = screen.getAllByTestId('machine-build')
    expect(fresh).toHaveTextContent('Program built 10 Dec 2026, linked to the checkout at abc1234')
    expect(stale).toHaveTextContent('Program built 8 Dec 2026, linked to the checkout at abc1234, with uncommitted changes')
    const warnings = screen.getAllByTestId('machine-program-stale')
    expect(warnings).toHaveLength(1)
    expect(warnings[0]).toHaveTextContent('older than this checkout')
    expect(warnings[0]).toHaveTextContent('Run the installer again')
  })

  it('CONTROL — a report from an install older than the field says nothing about a build', () => {
    render(<MachineList machines={[machine()]} />)
    expect(screen.queryByTestId('machine-build')).not.toBeInTheDocument()
    expect(screen.queryByTestId('machine-program-stale')).not.toBeInTheDocument()
  })

  it('CONTROL — an install of the version Council hands out says nothing about its version', () => {
    render(<MachineList machines={[machine()]} />)
    expect(screen.queryByTestId('machine-version')).not.toBeInTheDocument()
  })

  it('an agent is one short line; what does not fully work opens on request, technical reasons last', () => {
    const codex = agent({
      id: 'codex', name: 'Codex CLI', functions: functions({ activity: 'partly', 'file-knowledge': 'absent', checklist: 'not-yet' }),
    })
    render(<MachineList machines={[machine({ agents: [codex] })]} />)
    const line = screen.getByTestId('machine-agent')
    expect(within(line).getByTestId('agent-measure')).toHaveTextContent('5 of 8 functions work')
    expect(line).not.toHaveTextContent('hook:')
    expect(screen.queryByTestId('agent-details')).not.toBeInTheDocument()

    fireEvent.click(within(line).getByRole('button'))
    const details = within(line).getByTestId('agent-details')
    expect(details).toHaveTextContent('Works partly')
    expect(details).toHaveTextContent('Not in Codex CLI')
    expect(details).toHaveTextContent('Not in Codex CLI yet')
    expect(details).toHaveTextContent('Function file-knowledge')
    const technical = within(details).getByText('Technical details').closest('details')
    expect(technical).not.toHaveAttribute('open')
    expect(technical).toHaveTextContent('file-knowledge hook: the agent has no way')
  })

  it('an agent whose every function works has nothing to open', () => {
    render(<MachineList machines={[machine()]} />)
    const line = screen.getByTestId('machine-agent')
    expect(within(line).getByTestId('agent-measure')).toHaveTextContent('8 of 8 functions work')
    expect(within(line).getByRole('button')).toBeDisabled()
  })

  it('what does not fully work is not blamed on the agent it runs in', () => {
    const codex = agent({
      id: 'codex', name: 'Codex CLI', functions: functions({ activity: 'partly', 'file-knowledge': 'absent' }),
    })
    render(<MachineList machines={[machine({ agents: [codex] })]} />)
    fireEvent.click(within(screen.getByTestId('machine-agent')).getByRole('button'))
    const details = screen.getByTestId('agent-details')
    expect(details).toHaveTextContent('Works partly')
    expect(details).not.toHaveTextContent('the agent gives AI Council no way for the rest')
    expect(details).toHaveTextContent("whether the rest is the agent's own limit or AI Council's to do")
    expect(details).toHaveTextContent('Codex CLI gives AI Council no way to do this.')
  })

  it('an agent reported by an install older than the functions does not pass its old list off as today', () => {
    const old = agent({ id: 'qwen-code', name: 'Qwen Code', functions: [], missing: ['context hook: not measured yet'] })
    render(<MachineList machines={[machine({ agents: [old] })]} />)
    const line = screen.getByTestId('machine-agent')
    expect(line).toHaveTextContent('reported by an older install')
    expect(line).not.toHaveTextContent('not measured yet')
  })

  it('an agent without hooks says only the tools work there', () => {
    const desktop = agent({ id: 'claude-desktop', name: 'Claude Desktop', installed: ['mcp'], missing: ['hooks: the agent has none'], functions: [] })
    render(<MachineList machines={[machine({ agents: [desktop] })]} />)
    expect(screen.getByTestId('machine-agent')).toHaveTextContent("Claude Desktop has no hooks, so only AI Council's tools work there.")
  })

  it('names the system once — never "windows, windows x86_64" — and keeps its own spelling', () => {
    render(<MachineList machines={[
      machine({ os_name: 'windows', platform: 'windows x86_64' }),
      machine({ machine_id: 'mac', os_name: 'macOS 27.0.1', platform: 'Darwin arm64' }),
    ]} />)
    const [windows, mac] = screen.getAllByTestId('machine-row')
    expect(windows).toHaveTextContent('Windows · x86_64')
    expect(mac).toHaveTextContent('macOS 27.0.1 · arm64')
  })

  it('two computers of one person are told apart — each row carries its own mark, not only the system name', () => {
    const work = machine({ machine_id: 'aaaa1111-9e2b-4c3d-8e4f-000000000001' })
    const room = machine({ machine_id: 'bbbb2222-9e2b-4c3d-8e4f-000000000002' })
    render(<MachineList machines={[work, room]} />)
    const [first, second] = screen.getAllByTestId('machine-row')
    expect(first).toHaveTextContent('Ubuntu 24.04.1 LTS · Linux x86_64')
    expect(second).toHaveTextContent('Ubuntu 24.04.1 LTS · Linux x86_64')
    expect(within(first).getByTestId('machine-mark')).toHaveTextContent('aaaa1111')
    expect(within(second).getByTestId('machine-mark')).toHaveTextContent('bbbb2222')
    expect(within(first).getByTestId('machine-mark')).toHaveAttribute('title', 'computer aaaa1111-9e2b-4c3d-8e4f-000000000001')
  })

  it('CONTROL — the administrator reading every computer sees the same mark beside the owner', () => {
    render(<MachineList machines={[IVAN]} showOwner />)
    const row = screen.getByTestId('machine-row')
    expect(within(row).getByTestId('machine-mark')).toHaveTextContent('6f1c2b9e')
  })

  it('the person sees no owner and may remove their own computer', () => {
    const onRemove = vi.fn()
    render(<MachineList machines={[IVAN]} onRemove={onRemove} />)
    const row = screen.getByTestId('machine-row')
    expect(row).not.toHaveTextContent('Ivan Petrov')
    fireEvent.click(within(row).getByRole('button', { name: /remove/i }))
    expect(onRemove).toHaveBeenCalledWith(IVAN)
  })

  it('an empty list says no computer has reported — not that every computer works', () => {
    render(<MachineList machines={[]} showOwner />)
    expect(screen.getByTestId('machines-empty')).toHaveTextContent(/No computer has reported/)
    expect(screen.queryByTestId('machine-row')).not.toBeInTheDocument()
  })
})
