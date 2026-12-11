import { describe, expect, it } from 'vitest'

import type { AgentImpedimentsReport } from '../api/use-agent-impediments'
import type { HostProcess, HostProcessesResponse } from '../api/use-host-processes'
import type { KnowledgeReviewHealthReport, KnowledgeReviewProjectHealth } from '../api/use-knowledge-review'
import type { OrphanDataReport } from '../api/use-orphan-data'
import type { ResponseFidelityReport } from '../api/use-response-fidelity'
import type { SystemHealthResponse } from '../api/use-system-health'
import type { VectorIndexReport } from '../api/use-vector-index'
import type { HookMachine } from '@/features/machines/api/use-machines'
import {
  alertsMark,
  claudeCliMark,
  dataMark,
  jobsMark,
  knowledgeReviewMark,
  machinesMark,
} from './tab-marks'

/**
 * A tab hides what is on it, so its mark is the only thing a person sees of it until they open it.
 * Each mark is computed from the section's own verdict, and three states never collapse into two:
 * a report nobody could read is "unknown", never "quiet".
 */

const read = <T,>(data: T) => ({ data, isError: false })
const failed = { data: undefined, isError: true }
const pending = { data: undefined, isError: false }

function health(over: Partial<SystemHealthResponse> = {}): SystemHealthResponse {
  return { reachable: true, unreachable_reason: '', alerts: [], targets_up: 15, targets_down: 0, ...over }
}

describe('alerts', () => {
  it('counts what fires', () => {
    const alert = { name: 'ServiceDown' } as SystemHealthResponse['alerts'][number]
    expect(alertsMark(read(health({ alerts: [alert, alert] })))).toEqual({ tone: 'attention', words: '2 firing' })
  })
  it('a watchdog that did not answer is unknown, never quiet', () => {
    expect(alertsMark(read(health({ reachable: false })))).toEqual({ tone: 'unknown', words: 'no answer' })
    expect(alertsMark(failed).tone).toBe('unknown')
    expect(alertsMark(pending)).toEqual({ tone: 'unknown', words: 'asking' })
  })
  it('CONTROL — a reachable, quiet stack is quiet', () => {
    expect(alertsMark(read(health()))).toEqual({ tone: 'quiet', words: 'nothing firing' })
  })
})

function process(over: Partial<HostProcess> = {}): HostProcess {
  return {
    process: 'claude-bridge', instance: 'h:9100', scrape_up: true,
    calls: { answered: 1, error_result: 0, account_limit: 0, cli_failed: 0 },
    latest_call_outcome: 'answered', latest_call_at: 't', latest_answer_at: 't',
    latest_failure_at: '', latest_failure_outcome: '', latest_failure_reason: '',
    base_url: '', answered_by: '', ...over,
  }
}

function processes(rows: HostProcess[], reachable = true): HostProcessesResponse {
  return { reachable, unreachable_reason: '', processes: rows }
}

describe('Claude CLI', () => {
  it('counts the processes the model does not answer through, a down one included', () => {
    const mark = claudeCliMark(read(processes([
      process({ latest_call_outcome: 'error_result' }),
      process({ process: 'agent-job-worker', scrape_up: false }),
    ])))
    expect(mark).toEqual({ tone: 'attention', words: '2 not answering' })
  })
  it('a process that made no call is not measured, never answering', () => {
    const mark = claudeCliMark(read(processes([process(), process({ latest_call_outcome: '' })])))
    expect(mark).toEqual({ tone: 'unknown', words: 'not measured' })
  })
  it('no scraped process and no Prometheus are unknown', () => {
    expect(claudeCliMark(read(processes([])))).toEqual({ tone: 'unknown', words: 'not scraped' })
    expect(claudeCliMark(read(processes([], false)))).toEqual({ tone: 'unknown', words: 'no answer' })
  })
  it('CONTROL — every process answering is quiet', () => {
    expect(claudeCliMark(read(processes([process()])))).toEqual({ tone: 'quiet', words: 'answering' })
  })
})

function fidelity(over: Partial<ResponseFidelityReport> = {}): ResponseFidelityReport {
  return {
    routes_watched: 127, routes_observable: 67, routes_observed: 12, routes_with_drops: 0,
    responses_observed: 340, since_process_start: true, routes: [], ...over,
  }
}

function impediments(over: Partial<AgentImpedimentsReport> = {}): AgentImpedimentsReport {
  return { impediments: [], runs_examined: 128, examined_since_seconds: 0, ...over } as AgentImpedimentsReport
}

describe('gateway and jobs', () => {
  it('adds the dropping routes and the impediments', () => {
    const item = {} as AgentImpedimentsReport['impediments'][number]
    const mark = jobsMark(read(fidelity({ routes_with_drops: 2 })), read(impediments({ impediments: [item] })))
    expect(mark).toEqual({ tone: 'attention', words: '3 to look at' })
  })
  it('a report with no denominator is not measured', () => {
    expect(jobsMark(read(fidelity({ responses_observed: 0 })), read(impediments())).tone).toBe('unknown')
    expect(jobsMark(read(fidelity()), read(impediments({ runs_examined: 0 }))).tone).toBe('unknown')
    expect(jobsMark(failed, read(impediments())).tone).toBe('unknown')
  })
  it('CONTROL — both clean is quiet', () => {
    expect(jobsMark(read(fidelity()), read(impediments()))).toEqual({ tone: 'quiet', words: 'nothing lost' })
  })
})

function project(state: string, waiting = 0): KnowledgeReviewProjectHealth {
  return { project_id: state, state, waiting } as KnowledgeReviewProjectHealth
}

function review(projects: KnowledgeReviewProjectHealth[]): KnowledgeReviewHealthReport {
  return { projects } as KnowledgeReviewHealthReport
}

describe('knowledge review', () => {
  it('counts the projects waiting for a worker', () => {
    const mark = knowledgeReviewMark(read(review([project('waiting_for_worker', 4), project('working', 9)])))
    expect(mark).toEqual({ tone: 'attention', words: '1 waiting for a worker' })
  })
  it('CONTROL — a working queue is quiet and says how much waits', () => {
    expect(knowledgeReviewMark(read(review([project('working', 9), project('idle')])))).toEqual({
      tone: 'quiet', words: '9 queued',
    })
    expect(knowledgeReviewMark(read(review([])))).toEqual({ tone: 'quiet', words: 'nothing queued' })
  })
  it('an unread report is unknown', () => {
    expect(knowledgeReviewMark(failed)).toEqual({ tone: 'unknown', words: 'not read' })
  })
})

function orphans(over: Partial<OrphanDataReport> = {}): OrphanDataReport {
  return {
    swept: true, swept_at: 't', interval_seconds: 3600, failure: null, scopes_seen: 3,
    live_projects: 3, orphans: [], ...over,
  } as OrphanDataReport
}

function vectors(over: Partial<VectorIndexReport> = {}): VectorIndexReport {
  return {
    reconciled: true,
    latest: { started_at: 't', finished_at: 't', interval_seconds: 3600, failure: null, collections: [] },
    last_removal: null, generations: [], generations_error: null, ...over,
  }
}

function orphan(verdict: OrphanDataReport['orphans'][number]['verdict']): OrphanDataReport['orphans'][number] {
  return { verdict } as OrphanDataReport['orphans'][number]
}

describe('data', () => {
  it('counts what a person can purge — the section offers a button for those and only those', () => {
    const report = orphans({ orphans: [orphan('purgeable'), orphan('purgeable'), orphan('has_authored')] })
    expect(dataMark(read(report), read(vectors()))).toEqual({ tone: 'attention', words: '2 to purge' })
  })
  it('data that holds authored work is kept by design — no alarm, and the words say why', () => {
    const report = orphans({ orphans: [orphan('has_authored'), orphan('too_recent')] })
    expect(dataMark(read(report), read(vectors()))).toEqual({ tone: 'quiet', words: 'nothing to purge' })
  })
  it('a project nobody confirmed gone is unknown, not quiet', () => {
    const report = orphans({ orphans: [orphan('has_authored'), orphan('unconfirmed')] })
    expect(dataMark(read(report), read(vectors()))).toEqual({ tone: 'unknown', words: 'absence unconfirmed' })
  })
  it('a sweep that failed or never ran is not a clean one', () => {
    expect(dataMark(read(orphans({ failure: 'graph-service did not answer' })), read(vectors())).tone).toBe('unknown')
    expect(dataMark(read(orphans({ swept: false })), read(vectors())).tone).toBe('unknown')
    const partial = vectors({
      latest: { started_at: 't', finished_at: 't', interval_seconds: 3600, failure: 'page 4', collections: [] },
    })
    expect(dataMark(read(orphans()), read(partial)).tone).toBe('unknown')
    expect(dataMark(read(orphans()), read(vectors({ reconciled: false }))).tone).toBe('unknown')
  })
  it('CONTROL — both clean is quiet', () => {
    expect(dataMark(read(orphans()), read(vectors()))).toEqual({ tone: 'quiet', words: 'clean' })
  })
})

describe('Machines (HK-D11)', () => {
  const machine = (problems: string[], silent = false): HookMachine => ({
    machine_id: 'm', platform: 'Linux x86_64', os_name: 'Ubuntu 24.04', program: 'linux-x86_64',
    self_update: '', problems, agents: [], council_version: '', built_at: '', working_copy: '',
    program_stale: false, fully_working: problems.length === 0,
    owner_id: 'u', owner_name: 'Ivan', owner_email: 'ivan@example.test', first_seen_at: null, reported_at: null,
    silent, silent_after_hours: 72,
  })

  it('counts the computers that do not fully work', () => {
    const mark = machinesMark({ data: { machines: [machine(['no program']), machine([]), machine(['update failed'])] }, isError: false })
    expect(mark).toEqual({ tone: 'attention', words: '2 not fully working' })
  })

  it('no computer that has reported is unknown, never quiet', () => {
    expect(machinesMark({ data: { machines: [] }, isError: false })).toEqual({ tone: 'unknown', words: 'none reported' })
    expect(machinesMark({ isError: true }).tone).toBe('unknown')
  })

  it('a computer that stopped reporting is never counted as working (defect 8018a9d4)', () => {
    expect(machinesMark({ data: { machines: [machine([]), machine([], true)] }, isError: false }))
      .toEqual({ tone: 'quiet', words: '1 working, 1 silent' })
    expect(machinesMark({ data: { machines: [machine([], true)] }, isError: false }))
      .toEqual({ tone: 'unknown', words: '1 not heard from' })
  })

  it('CONTROL — every computer working is quiet, and says how many', () => {
    expect(machinesMark({ data: { machines: [machine([]), machine([])] }, isError: false })).toEqual({ tone: 'quiet', words: '2 working' })
  })
})
