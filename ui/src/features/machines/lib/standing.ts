import type { HookMachine, HookMachineAgent, HookMachineFunction } from '../api/use-machines'

/**
 * What a computer's row says first (HK-7.11): one verdict, then what to do. The words are judged
 * here from the computer's own report — its problems, how long ago it spoke, the version it runs —
 * and never from a second copy of what the hook program decided about each agent: an agent's
 * functions are its program's own words (`functions`), shown as they came.
 */

export type MachineTone = 'attention' | 'silent' | 'quiet'

export interface MachineVerdict {
  tone: MachineTone
  title: string
  /**
   * It reported a problem, but not recently: what follows is its last report's, not the state of
   * today. A silent computer with nine-day-old problems must not read as "Needs attention" — the
   * person would go looking for something that may have been fixed the same day.
   */
  stale: boolean
}

/**
 * Not heard from when it stopped reporting — that outranks what its last report said; needs
 * attention when it reported a problem and is still speaking; else nothing to fix.
 */
export function machineVerdict(machine: HookMachine, now: number = Date.now()): MachineVerdict {
  if (machine.silent) {
    return { tone: 'silent', title: `Not heard from ${quietFor(machine.reported_at, now)}`, stale: machine.problems.length > 0 }
  }
  if (machine.problems.length > 0) return { tone: 'attention', title: 'Needs attention', stale: false }
  return { tone: 'quiet', title: 'Nothing to fix here', stale: false }
}

/** How long ago a computer last spoke, in words; the exact moment travels in the title beside it. */
export function reportedAgo(reportedAt: string | null, now: number = Date.now()): string {
  if (!reportedAt) return 'never'
  const minutes = Math.floor((now - Date.parse(reportedAt)) / 60_000)
  if (!Number.isFinite(minutes) || minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h ago`
  const days = Math.floor(hours / 24)
  return `${days} day${days === 1 ? '' : 's'} ago`
}

function quietFor(reportedAt: string | null, now: number): string {
  if (!reportedAt) return 'yet'
  const days = Math.floor((now - Date.parse(reportedAt)) / 86_400_000)
  if (days < 1) return 'for a while'
  return `in ${days} day${days === 1 ? '' : 's'}`
}

export type VersionStanding = 'current' | 'older' | 'link' | 'unknown'

/**
 * The install's version against the one Council hands out now (the digest a self-update checks).
 * An install linked to a working tree never updates itself: it says so by naming its checkout, and
 * an install older than that field by its empty digest.
 */
export function versionStanding(machine: HookMachine, served: string | undefined): VersionStanding {
  if (machine.working_copy) return 'link'
  if (!machine.council_version) return 'link'
  if (!served) return 'unknown'
  return machine.council_version === served ? 'current' : 'older'
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "10 Dec 2026" in UTC — the day the build was made, as the report wrote it; "" when it names none. */
export function builtOn(iso: string): string {
  if (!iso) return ''
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  return `${at.getUTCDate()} ${MONTHS[at.getUTCMonth()]} ${at.getUTCFullYear()}`
}

/**
 * Which build of the hook program computed the numbers in this row (HK-7.50). Every count on the
 * row — an agent's functions, a level's shortcomings — is the installed program's verdict, so a row
 * from a build the checkout has moved past has to read as one. `says` is empty for a report from an
 * install older than the field: unknown, not "current".
 */
export function programBuild(machine: HookMachine): { says: string; stale: boolean } {
  const day = builtOn(machine.built_at)
  if (!day) return { says: '', stale: false }
  const from = machine.working_copy ? `, linked to the checkout at ${machine.working_copy}` : ''
  return { says: `Program built ${day}${from}`, stale: machine.program_stale }
}

/** The order in which a person reads what does not fully work, and the words for each kind. */
export const NOT_WORKING: { state: string; heading: (agent: string) => string; says: (agent: string) => string }[] = [
  {
    state: 'partly',
    heading: () => 'Works partly',
    says: (agent) =>
      `Part of it runs in ${agent}. Each reason below says whether the rest is the agent's own limit or AI Council's to do.`,
  },
  {
    state: 'absent',
    heading: (agent) => `Not in ${agent}`,
    says: (agent) => `${agent} gives AI Council no way to do this.`,
  },
  {
    state: 'not-yet',
    heading: (agent) => `Not in ${agent} yet`,
    says: (agent) => `AI Council has not yet worked out how to do this in ${agent}. Nothing to do on your side.`,
  },
  {
    state: 'unchecked',
    heading: () => 'Never seen running',
    says: (agent) => `Built from ${agent}'s documentation; no live session has run it yet.`,
  },
]

export interface AgentMeasure {
  /** Functions that work whole. */
  works: number
  total: number
  /** Count per state that is not "works", in reading order. */
  others: { state: string; count: number }[]
}

export function agentMeasure(functions: HookMachineFunction[]): AgentMeasure {
  const count = (state: string) => functions.filter((f) => f.state === state).length
  return {
    works: count('works'),
    total: functions.length,
    others: NOT_WORKING.map(({ state }) => ({ state, count: count(state) })).filter((it) => it.count > 0),
  }
}

/** Whether the agent has Council's hooks at all — without them there are no functions to count. */
export function hasHooks(agent: HookMachineAgent): boolean {
  return agent.installed.includes('hooks')
}

/** Why the agent has no hooks of Council's, from what its install recorded of the level. */
export function whyNoHooks(agent: HookMachineAgent): string {
  const said = agent.missing.find((line) => line.startsWith('hooks: '))?.slice('hooks: '.length) ?? ''
  const name = agent.name || agent.id
  if (said === 'the agent has none') return `${name} has no hooks, so only AI Council's tools work there.`
  if (said === 'not established for this agent') {
    return `AI Council has not yet worked out whether ${name} can run its automatic checks; its tools work.`
  }
  if (said === 'Council leaves it out') return `Council's tools work in ${name}; its automatic checks are left out on purpose.`
  if (said) return `AI Council's automatic checks are not in ${name} yet; its tools work.`
  return `Only AI Council's tools work in ${name}.`
}

/**
 * The mark that tells two computers of one person apart (defect 5c012fa1): the first eight
 * characters of the random id the installer keeps on the computer in `.ai-council-machine-id`.
 * Council never learns the computer's name (HK-D11) and a report carries no key of the install, so
 * this id is the one handle both the screen and the machine itself have — the full id is in the
 * mark's title.
 */
export function machineMark(machine: HookMachine): string {
  return machine.machine_id.slice(0, 8)
}

/** The system named once: "Windows Server 2022 · x86_64", never "windows, windows x86_64". */
export function systemName(machine: HookMachine): string {
  const [kernel = '', arch = ''] = machine.platform.split(' ')
  const given = machine.os_name || kernel
  const os = given === given.toLowerCase() ? given.charAt(0).toUpperCase() + given.slice(1) : given
  if (!os) return ''
  const named = os.toLowerCase().startsWith(kernel.toLowerCase()) || /^(macos|windows)/i.test(os)
  const tail = named || !kernel ? arch : `${kernel} ${arch}`
  return [os, tail].filter(Boolean).join(' · ')
}
