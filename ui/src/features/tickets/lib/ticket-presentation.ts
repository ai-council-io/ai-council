// Shared status vocabulary → UI presentation for the ticketing feature. Kept
// in one place so the settings page, the per-project sources section and the
// tickets list all speak with one voice (and one colour system) — and out of
// the component file so that one exports only StatusPill (Fast Refresh).
import type {
  TicketPollStatus,
  TicketIngestStatus,
} from '../api/use-ticket-sources'
import type { TicketDistillState } from '../api/use-tickets'
import { ticketProvider } from '../api/ticket-providers'

export interface Tone {
  label: string
  cls: string
}

const NEUTRAL: Tone = {
  label: 'Unknown',
  cls: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
}

// Poll verdict (proto TicketSourceStatus.status). Only ``OK`` is green — a
// binding that has never answered is never dressed up as healthy.
const POLL_TONE: Record<string, Tone> = {
  OK: {
    label: 'Synced',
    cls: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300',
  },
  // The neutral words; `pollTone` names the credential with the tracker's own word when it
  // knows the tracker (see `CREDENTIAL_LABELS`).
  NO_CREDENTIAL: {
    label: 'No credentials',
    cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  },
  UNAUTHORIZED: {
    label: 'Credentials rejected',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  FORBIDDEN: {
    label: 'Access denied',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  NOT_FOUND: {
    label: 'Project not found',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  UNREACHABLE: {
    label: 'Unreachable',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  // Amber, not red: nothing failed. The tickets arrived and distilled; they are simply
  // about code this project does not contain. Same amber as `NO_CREDENTIAL`, which is the
  // other "your configuration, not our outage" state.
  CODE_MISMATCH: {
    label: 'Code mismatch',
    cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  },
}

// The verdicts that are about the credential itself, worded with the tracker's own name for
// it: "No token" on a GitHub binding, "No key" on a Redmine one. A GitHub binding that said
// "No API key" sent its reader looking for a key GitHub does not have (2026-09-28).
const CREDENTIAL_LABELS: Record<string, (noun: string) => string> = {
  NO_CREDENTIAL: (noun) => `No ${noun}`,
  UNAUTHORIZED: (noun) => `${noun.charAt(0).toUpperCase()}${noun.slice(1)} rejected`,
}

export function pollTone(status: TicketPollStatus | string, provider = ''): Tone {
  if (!status) {
    return {
      label: 'Not polled yet',
      cls: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400',
    }
  }
  const tone = POLL_TONE[status] ?? { ...NEUTRAL, label: status }
  const noun = ticketProvider(provider)?.keyNoun
  const worded = CREDENTIAL_LABELS[status]
  return noun && worded ? { ...tone, label: worded(noun) } : tone
}

// distill_state on a :Ticket node (knowledge/note/1149a495468347efa78da9a106d06e8a).
const DISTILL_TONE: Record<string, Tone> = {
  distilled: {
    label: 'Distilled',
    cls: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300',
  },
  pending: {
    label: 'Pending',
    cls: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400',
  },
  failed: {
    label: 'Distill failed',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  stale: {
    label: 'Stale',
    cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  },
}

export function distillTone(state: TicketDistillState | string): Tone {
  if (!state) {
    return { ...NEUTRAL, label: 'No state' }
  }
  return DISTILL_TONE[state] ?? { ...NEUTRAL, label: state }
}

// Ingest-run status in the journal (distilled | failed | skipped).
const INGEST_TONE: Record<string, Tone> = {
  distilled: {
    label: 'Distilled',
    cls: 'text-emerald-700 dark:text-emerald-400',
  },
  failed: { label: 'Failed', cls: 'text-red-600 dark:text-red-400' },
  skipped: { label: 'Skipped', cls: 'text-muted-foreground' },
}

export function ingestTone(status: TicketIngestStatus | string): Tone {
  return INGEST_TONE[status] ?? { label: status, cls: 'text-muted-foreground' }
}

/** Unix-seconds → local datetime, or an em dash when absent. */
export function formatWhen(seconds: number | null | undefined): string {
  if (!seconds) return '—'
  return new Date(seconds * 1000).toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}


// Convention severity → pill. The order is the order of obligation, and it is real
// information rather than decoration: a rule that MUST be obeyed and one that is worth
// knowing are different obligations, and a reader scanning a ticket needs to see which.
const CONVENTION_TONE: Record<string, Tone> = {
  must: {
    label: 'Must',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  should: {
    label: 'Should',
    cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  },
  note: {
    label: 'Note',
    cls: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
  },
}

export function conventionTone(severity: string): Tone {
  return CONVENTION_TONE[severity?.toLowerCase()] ?? CONVENTION_TONE.note
}

// Problem severity → pill. Separate vocabulary from conventions on purpose: "must" is an
// obligation and "critical" is a measurement, and dressing them in one scale would say
// they are the same kind of claim.
const RISK_TONE: Record<string, Tone> = {
  critical: {
    label: 'Critical',
    cls: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  },
  high: {
    label: 'High',
    cls: 'bg-orange-100 text-orange-800 dark:bg-orange-950 dark:text-orange-300',
  },
  medium: {
    label: 'Medium',
    cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  },
  low: {
    label: 'Low',
    cls: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
  },
}

export function riskTone(severity: string): Tone {
  return RISK_TONE[severity?.toLowerCase()] ?? RISK_TONE.medium
}
