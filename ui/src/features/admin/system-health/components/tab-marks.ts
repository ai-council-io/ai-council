import { useAgentImpediments, type AgentImpedimentsReport } from '../api/use-agent-impediments'
import { useHostProcesses, type HostProcessesResponse } from '../api/use-host-processes'
import { useKnowledgeReview, type KnowledgeReviewHealthReport } from '../api/use-knowledge-review'
import { useOrphanData, type OrphanDataReport } from '../api/use-orphan-data'
import { useResponseFidelity, type ResponseFidelityReport } from '../api/use-response-fidelity'
import type { SystemHealthResponse } from '../api/use-system-health'
import { useVectorIndex, type VectorIndexReport } from '../api/use-vector-index'
import { useEveryMachine, type HookMachineList } from '@/features/machines/api/use-machines'
import type { TabId } from '../lib/address'
import { fidelityOf, standingOf, verdictOf } from '../lib/section-verdicts'

/**
 * What each tab of System health says about itself while it is closed.
 *
 * A tab hides what is on it, so its mark is all a person sees of an area until they open it — an
 * area that went bad must not go quiet because another tab is open. Each mark is computed from
 * the SAME verdict its section renders (`verdictOf`, `fidelityOf`, `standingOf`, the server's
 * project `state`), never from a second reading of the report, and it has three tones, never two:
 * a report nobody could read is `unknown`, not `quiet`. The words travel with the tone, so the
 * mark reads without its colour.
 */

export type Tone = 'quiet' | 'attention' | 'unknown'

export interface TabMark {
  tone: Tone
  words: string
}

/** A query's result as the marks need it — whatever react-query returns has this shape. */
export interface Read<T> {
  data?: T
  isError: boolean
}

const NOT_READ: TabMark = { tone: 'unknown', words: 'not read' }
const ASKING: TabMark = { tone: 'unknown', words: 'asking' }
const NO_ANSWER: TabMark = { tone: 'unknown', words: 'no answer' }
const NOT_MEASURED: TabMark = { tone: 'unknown', words: 'not measured' }

function unread(...reads: Read<unknown>[]): TabMark | null {
  if (reads.some((r) => r.isError)) return NOT_READ
  return reads.some((r) => r.data === undefined) ? ASKING : null
}

function attention(count: number, words: string): TabMark {
  return { tone: 'attention', words: `${count} ${words}` }
}

export function alertsMark(health: Read<SystemHealthResponse>): TabMark {
  const data = health.data
  if (!data) return unread(health) ?? ASKING
  if (!data.reachable) return NO_ANSWER
  if (data.alerts.length > 0) return attention(data.alerts.length, 'firing')
  return { tone: 'quiet', words: 'nothing firing' }
}

export function claudeCliMark(hosts: Read<HostProcessesResponse>): TabMark {
  const data = hosts.data
  if (!data) return unread(hosts) ?? ASKING
  if (!data.reachable) return NO_ANSWER
  if (data.processes.length === 0) return { tone: 'unknown', words: 'not scraped' }
  const verdicts = data.processes.map(verdictOf)
  const failing = verdicts.filter((v) => v === 'down' || v === 'fails' || v === 'limited').length
  if (failing > 0) return attention(failing, 'not answering')
  if (verdicts.includes('unknown')) return NOT_MEASURED
  return { tone: 'quiet', words: 'answering' }
}

export function jobsMark(
  fidelity: Read<ResponseFidelityReport>,
  impediments: Read<AgentImpedimentsReport>,
): TabMark {
  const waiting = unread(fidelity, impediments)
  if (waiting || !fidelity.data || !impediments.data) return waiting ?? ASKING
  const dropping = fidelityOf(fidelity.data) === 'dropping' ? fidelity.data.routes_with_drops : 0
  const impeded = standingOf(impediments.data) === 'impeded' ? impediments.data.impediments.length : 0
  if (dropping + impeded > 0) return attention(dropping + impeded, 'to look at')
  const measured = fidelityOf(fidelity.data) === 'clean' && standingOf(impediments.data) === 'clean'
  return measured ? { tone: 'quiet', words: 'nothing lost' } : NOT_MEASURED
}

export function knowledgeReviewMark(review: Read<KnowledgeReviewHealthReport>): TabMark {
  const data = review.data
  if (!data) return unread(review) ?? ASKING
  const stuck = data.projects.filter((p) => p.state === 'waiting_for_worker').length
  if (stuck > 0) return attention(stuck, 'waiting for a worker')
  const queued = data.projects.reduce((sum, p) => sum + p.waiting, 0)
  return { tone: 'quiet', words: queued > 0 ? `${queued} queued` : 'nothing queued' }
}

export function dataMark(orphans: Read<OrphanDataReport>, vectors: Read<VectorIndexReport>): TabMark {
  const waiting = unread(orphans, vectors)
  if (waiting || !orphans.data || !vectors.data) return waiting ?? ASKING
  // The section's own verdicts decide: only `purgeable` carries a Purge button. Data that holds
  // authored work is kept by design and written recently may be work in progress — neither is a
  // thing to do, so neither lights the mark.
  const verdicts = orphans.data.orphans.map((o) => o.verdict)
  const purgeable = verdicts.filter((v) => v === 'purgeable').length
  if (purgeable > 0) return attention(purgeable, 'to purge')
  if (verdicts.includes('unconfirmed')) return { tone: 'unknown', words: 'absence unconfirmed' }
  if (orphans.data.failure || vectors.data.latest?.failure) return { tone: 'unknown', words: 'partly checked' }
  if (!orphans.data.swept || !vectors.data.reconciled) return { tone: 'unknown', words: 'not swept yet' }
  return { tone: 'quiet', words: verdicts.length > 0 ? 'nothing to purge' : 'clean' }
}

/**
 * Computers with Council's hooks (HK-D11): those that reported something not working, counted; none
 * reported is not measured — a stack nobody installed hooks from is not a stack whose hooks all work.
 * "Not fully working" is the computer's own report, the same field the rows are ordered by; a computer
 * that stopped reporting (`silent`, defect 8018a9d4) is never counted as working.
 */
export function machinesMark(machines: Read<HookMachineList>): TabMark {
  const data = machines.data
  if (!data) return unread(machines) ?? ASKING
  if (data.machines.length === 0) return { tone: 'unknown', words: 'none reported' }
  const troubled = data.machines.filter((m) => !m.fully_working).length
  if (troubled > 0) return attention(troubled, 'not fully working')
  const silent = data.machines.filter((m) => m.silent).length
  const heard = data.machines.length - silent
  if (heard === 0) return { tone: 'unknown', words: `${silent} not heard from` }
  return { tone: 'quiet', words: silent > 0 ? `${heard} working, ${silent} silent` : `${heard} working` }
}

/**
 * Every mark, live whichever tab is open: the page asks each report itself, so a closed tab's
 * report keeps being read. react-query shares each query with the section that renders it.
 */
export function useTabMarks(health: Read<SystemHealthResponse>): Record<TabId, TabMark> {
  const hosts = useHostProcesses()
  const fidelity = useResponseFidelity()
  const impediments = useAgentImpediments()
  const review = useKnowledgeReview()
  const orphans = useOrphanData()
  const vectors = useVectorIndex()
  const machines = useEveryMachine()
  return {
    alerts: alertsMark(health),
    'claude-cli': claudeCliMark(hosts),
    jobs: jobsMark(fidelity, impediments),
    'knowledge-review': knowledgeReviewMark(review),
    data: dataMark(orphans, vectors),
    machines: machinesMark(machines),
  }
}
