import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

import type { ConnectionCheck, HostProcess, HostProcessesResponse } from '../api/use-host-processes'

let reply: { data?: HostProcessesResponse; isLoading: boolean; isError: boolean }
let check: {
  mutate: () => void
  isPending: boolean
  data?: ConnectionCheck
  error: unknown
  submittedAt: number
}

vi.mock('../api/use-host-processes', () => ({
  useHostProcesses: () => reply,
  useConnectionCheck: () => check,
}))

import { HostProcessesSection } from './HostProcessesSection'

function hostProcess(over: Partial<HostProcess> = {}): HostProcess {
  return {
    process: 'claude-bridge',
    instance: 'host.docker.internal:9100',
    scrape_up: true,
    calls: { answered: 4, error_result: 0, account_limit: 0, cli_failed: 0 },
    latest_call_outcome: 'answered',
    latest_call_at: '2026-10-30T08:46:40Z',
    latest_answer_at: '2026-10-30T08:46:40Z',
    latest_failure_at: '',
    latest_failure_outcome: '',
    latest_failure_reason: '',
    base_url: 'http://proxy.corp:8317',
    answered_by: '',
    ...over,
  }
}

function show(processes: HostProcess[], reachable = true, reason = '') {
  reply = {
    data: { reachable, unreachable_reason: reason, processes },
    isLoading: false,
    isError: false,
  }
  render(<HostProcessesSection />)
}

function row(name: string): HTMLElement {
  return screen.getByTestId(`host-process-${name}`)
}

beforeEach(() => {
  reply = { isLoading: true, isError: false }
  check = { mutate: vi.fn(), isPending: false, data: undefined, error: null, submittedAt: 0 }
})

describe('HostProcessesSection (RN-1.0)', () => {
  it('says what each process serves and that the model answered through it, with where', () => {
    show([hostProcess()])
    const bridge = row('claude-bridge')
    expect(bridge).toHaveTextContent('AI chat')
    expect(bridge).toHaveTextContent(/model answered/i)
    expect(bridge).toHaveTextContent('http://proxy.corp:8317')
    expect(bridge).toHaveAttribute('data-verdict', 'answers')
  })

  it('names who answered when the process reports it, and says so when it does not', () => {
    show([
      hostProcess({ process: 'agent-job-worker', answered_by: 'gpt-5-codex' }),
      hostProcess(),
    ])
    expect(row('agent-job-worker')).toHaveTextContent('gpt-5-codex')
    expect(row('claude-bridge')).toHaveTextContent(/not reported/i)
  })

  it('a failed latest call shows its own words and reads as not answering', () => {
    show([hostProcess({
      latest_call_outcome: 'error_result',
      latest_call_at: '2026-10-30T08:56:40Z',
      latest_failure_at: '2026-10-30T08:56:40Z',
      latest_failure_outcome: 'error_result',
      latest_failure_reason: 'API Error: 401 invalid token',
      calls: { answered: 4, error_result: 2, account_limit: 0, cli_failed: 0 },
    })])
    const bridge = row('claude-bridge')
    expect(bridge).toHaveAttribute('data-verdict', 'fails')
    expect(bridge).toHaveTextContent('API Error: 401 invalid token')
  })

  it('a process with no call since it started is not measured — a dash, never a zero verdict', () => {
    show([hostProcess({
      process: 'agent-job-worker',
      latest_call_outcome: '',
      latest_call_at: '',
      latest_answer_at: '',
      base_url: '',
      calls: { answered: 0, error_result: 0, account_limit: 0, cli_failed: 0 },
    })])
    const worker = row('agent-job-worker')
    expect(worker).toHaveAttribute('data-verdict', 'unknown')
    expect(worker).toHaveTextContent(/no claude call since it started/i)
    expect(within(worker).getByTestId('latest-call')).toHaveTextContent('—')
  })

  it('a process with no answer names no address — an empty base_url there is not Anthropic', () => {
    show([hostProcess({
      latest_call_outcome: 'cli_failed',
      latest_answer_at: '',
      base_url: '',
      calls: { answered: 0, error_result: 0, account_limit: 0, cli_failed: 1 },
    })])
    const bridge = row('claude-bridge')
    expect(bridge).not.toHaveTextContent(/Anthropic/)
    expect(bridge).toHaveTextContent(/no answer yet/i)
    expect(within(bridge).getByTestId('call-ledger')).toHaveTextContent('1')
  })

  it('a process that does not answer its scrape shows no counts at all', () => {
    show([hostProcess({ scrape_up: false, calls: {}, latest_call_outcome: '' })])
    const bridge = row('claude-bridge')
    expect(bridge).toHaveAttribute('data-verdict', 'down')
    expect(bridge).toHaveTextContent(/does not answer its scrape/i)
    expect(within(bridge).queryByTestId('call-ledger')).toBeNull()
  })

  it('the account limit is its own state, not a broken address', () => {
    show([hostProcess({
      latest_call_outcome: 'account_limit',
      latest_failure_outcome: 'account_limit',
      latest_failure_reason: 'Claude AI usage limit reached',
    })])
    expect(row('claude-bridge')).toHaveAttribute('data-verdict', 'limited')
  })

  it('counts every outcome since the process started, zeros included', () => {
    show([hostProcess({ calls: { answered: 12, error_result: 0, account_limit: 0, cli_failed: 3 } })])
    const ledger = within(row('claude-bridge')).getByTestId('call-ledger')
    expect(ledger).toHaveTextContent('12')
    expect(ledger).toHaveTextContent('3')
    expect(ledger).toHaveTextContent(/CLI failed/)
  })

  it('an unreachable Prometheus says the list says nothing', () => {
    show([], false, 'ConnectError while contacting http://prometheus:9090')
    expect(screen.getByText(/ConnectError while contacting/)).toBeInTheDocument()
    expect(screen.getByText(/says nothing/i)).toBeInTheDocument()
  })

  it('an empty list from a reachable Prometheus is not health either', () => {
    show([])
    expect(screen.getByText(/scrapes no host process/i)).toBeInTheDocument()
  })
})

function answered(over: Partial<ConnectionCheck> = {}): ConnectionCheck {
  return {
    verdict: 'answered', reason: '', answered_by: ['gpt-5-codex'], base_url: 'http://proxy.corp:8317',
    cli_version: '2.1.281 (Claude Code)', cli_version_problem: '', seconds: 3.24,
    process: 'agent-job-worker', ...over,
  }
}

describe('Check now (RN-1.0)', () => {
  it('asks once per press, and only when pressed', () => {
    show([hostProcess()])
    expect(check.mutate).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /check now/i }))
    expect(check.mutate).toHaveBeenCalledTimes(1)
  })

  it('cannot be pressed again while a check runs, and says how long it may take', () => {
    check.isPending = true
    show([hostProcess()])
    expect(screen.getByRole('button', { name: /checking/i })).toBeDisabled()
    expect(screen.getByTestId('connection-check')).toHaveTextContent(/up to a minute/i)
  })

  it('an answer names who answered, where, through which CLI, and how long it took', () => {
    check.data = answered()
    show([hostProcess()])
    const result = screen.getByTestId('connection-check')
    expect(result).toHaveAttribute('data-verdict', 'answered')
    expect(result).toHaveTextContent('gpt-5-codex')
    expect(result).toHaveTextContent('http://proxy.corp:8317')
    expect(result).toHaveTextContent('2.1.281 (Claude Code)')
    expect(result).toHaveTextContent('3.2 s')
    expect(result).toHaveTextContent('agent-job-worker')
  })

  it('a model that did not answer shows the words the run ended with', () => {
    check.data = answered({ verdict: 'not_answered', reason: 'API Error: 401 invalid token', answered_by: [] })
    show([hostProcess()])
    const result = screen.getByTestId('connection-check')
    expect(result).toHaveAttribute('data-verdict', 'not_answered')
    expect(result).toHaveTextContent('API Error: 401 invalid token')
    expect(result).not.toHaveTextContent(/answered by/i)
  })

  it('the account limit is its own verdict', () => {
    check.data = answered({ verdict: 'account_limit', reason: 'Claude AI usage limit reached', answered_by: [] })
    show([hostProcess()])
    expect(screen.getByTestId('connection-check')).toHaveAttribute('data-verdict', 'account_limit')
  })

  it('an unread CLI version says why rather than going blank', () => {
    check.data = answered({ cli_version: '', cli_version_problem: 'claude --version exited 3: boom' })
    show([hostProcess()])
    expect(screen.getByTestId('connection-check')).toHaveTextContent('claude --version exited 3: boom')
  })

  it('a check that could not run carries the server\'s sentence', () => {
    check.error = Object.assign(new Error('the connection check could not run: no agent-job-worker took it'), {
      isAxiosError: true,
      response: { status: 503, data: { detail: 'the connection check could not run: no agent-job-worker took it' } },
    })
    show([hostProcess()])
    const result = screen.getByTestId('connection-check')
    expect(result).toHaveAttribute('data-verdict', 'not_run')
    expect(result).toHaveTextContent('no agent-job-worker took it')
  })

  it('stays available when Prometheus is down — the check does not read it', () => {
    show([], false, 'ConnectError')
    expect(screen.getByRole('button', { name: /check now/i })).toBeEnabled()
  })
})
