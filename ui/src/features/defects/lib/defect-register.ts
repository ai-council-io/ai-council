/**
 * The defect register as the Defects page reads and moves it (ADR-234, DF-6.1).
 *
 * A defect is a knowledge entry tagged `defect`; its status, severity and component are tags,
 * exactly one of each. graph-service refuses a write that breaks that — this module never judges
 * the tags, it only reads them and composes a status change.
 *
 * The status rules and the section a change appends are a COPY of `update_defect`'s
 * (`services/mcp-server/src/mcp_server/tools/defects_tool.py`): a person on this page and an agent
 * with the tool must be refused the same changes in the same words. One case file holds both
 * (`__fixtures__/defect-register-cases.json`, read by this module's test and by
 * `tests/unit/test_mcp_server/test_the_defect_page_moves_a_status_by_the_tool_s_rules.py`).
 * Change a rule there first, then here.
 */

export const DEFECT_TAG = 'defect'
const STATUS_PREFIX = 'defect-status-'
const SEVERITY_PREFIX = 'defect-severity-'
const COMPONENT_PREFIX = 'defect-component-'

export const STATUSES = ['open', 'in-progress', 'fixed', 'wontfix', 'duplicate'] as const
export type Status = (typeof STATUSES)[number]
export const SEVERITIES = ['blocker', 'major', 'minor'] as const
export type Severity = (typeof SEVERITIES)[number]
/** What a group reads as when an entry has no tag of it, or more than one. */
export type GroupLabel = string | 'none' | 'several'

/** In-progress counts as open (ADR-234, decision 7). */
export const ACTIVE: readonly Status[] = ['open', 'in-progress']

/** Which status may follow which; `''` is an entry with no status (or several), which may take any. */
export const NEXT_STATUS: Readonly<Record<Status | '', readonly Status[]>> = {
  '': STATUSES,
  open: ['in-progress', 'fixed', 'wontfix', 'duplicate'],
  'in-progress': ['open', 'fixed', 'wontfix', 'duplicate'],
  fixed: ['open'],
  wontfix: ['open'],
  duplicate: ['open'],
}

export interface DefectTags {
  /** The one status, or `''` when the entry has none or several. */
  status: Status | ''
  statusLabel: GroupLabel
  severity: GroupLabel
  component: GroupLabel
}

function group(tags: readonly string[], prefix: string): string[] {
  return [...new Set(tags.filter((t) => t.startsWith(prefix)).map((t) => t.slice(prefix.length)))]
}

function label(values: readonly string[]): GroupLabel {
  if (values.length > 1) return 'several'
  return values[0] ?? 'none'
}

export function defectTags(tags: readonly string[]): DefectTags {
  const statuses = group(tags, STATUS_PREFIX)
  return {
    status: statuses.length === 1 ? (statuses[0] as Status) : '',
    statusLabel: label(statuses),
    severity: label(group(tags, SEVERITY_PREFIX)),
    component: label(group(tags, COMPONENT_PREFIX)),
  }
}

/** A defect's id: the first 8 characters of the hash that ends its FQN (ADR-234, decision 3). */
export function shortId(fqn: string): string {
  return fqn.slice(fqn.lastIndexOf('/') + 1).slice(0, 8)
}

const DAY_MS = 86_400_000

/** Whole days since the entry was created; `null` when the listing carried no date it could read. */
export function ageDays(createdAt: string | null | undefined, today: Date): number | null {
  if (!createdAt) return null
  const created = Date.parse(createdAt)
  if (Number.isNaN(created)) return null
  return Math.max(Math.floor((today.getTime() - created) / DAY_MS), 0)
}

// ---------------------------------------------------------------------------
// The register: rows and counts
// ---------------------------------------------------------------------------

export interface DefectSource {
  fqn: string
  title: string
  tags: string[]
  created_at: string | null
  /** When the text the reader sees was last written (DF-8.3); absent from an answer that predates it. */
  updated_at?: string | null
}

/** The register's mark for an entry nobody has settled yet: a cause not traced, or a word owed by the owner. */
export const TRIAGE_TAG = 'defect-triage-needed'

export interface DefectRow extends DefectTags {
  /** Every component the entry names — one, unless its tags are broken; `component` labels them. */
  components: string[]
  /** Tagged `defect-triage-needed`. */
  triage: boolean
  fqn: string
  id: string
  title: string
  createdAt: string | null
  /** When the entry's text was last written — for a closed defect, when it was closed or last touched after. */
  updatedAt: string | null
}

export interface DefectRegister {
  rows: DefectRow[]
  total: number
  byStatus: Record<Status | 'none' | 'several', number>
  openBySeverity: Record<Severity | 'none' | 'several', number>
  /** Entries in no status count — none or several status tags. Shown on every answer, zero too. */
  withoutStatus: number
}

/**
 * graph-service's counts of the register (`GET …/defects`, `defect_tags.register_counts`, DF-7.7) — what
 * `list_defects` prints and the project tile draws, without the rows. The page counts its own rows with
 * `readRegister` because its facets count what the other filter leaves; the case file holds the two equal.
 */
export interface DefectCounts {
  total: number
  by_status: Record<Status | 'none' | 'several', number>
  open_by_severity: Record<Severity | 'none' | 'several', number>
}

/** The register's answer: the counts always, the rows when asked (`null` — not asked). */
export interface DefectRegisterAnswer {
  counts: DefectCounts
  rows: DefectSource[] | null
}

/** Every entry tagged `defect`, counted as `list_defects` counts them; rows newest first. */
export function readRegister(entries: readonly DefectSource[]): DefectRegister {
  const rows: DefectRow[] = entries
    .filter((e) => e.tags.includes(DEFECT_TAG))
    .map((e) => ({
      ...defectTags(e.tags),
      components: group(e.tags, COMPONENT_PREFIX),
      triage: e.tags.includes(TRIAGE_TAG),
      fqn: e.fqn,
      id: shortId(e.fqn),
      title: e.title,
      createdAt: e.created_at,
      updatedAt: e.updated_at ?? null,
    }))
    .sort((a, b) => (b.createdAt ?? '').localeCompare(a.createdAt ?? ''))
  const byStatus = { open: 0, 'in-progress': 0, fixed: 0, wontfix: 0, duplicate: 0, none: 0, several: 0 }
  const openBySeverity = { blocker: 0, major: 0, minor: 0, none: 0, several: 0 }
  for (const row of rows) {
    byStatus[row.statusLabel as keyof typeof byStatus] += 1
    if (row.status && ACTIVE.includes(row.status)) {
      const key = row.severity in openBySeverity ? (row.severity as keyof typeof openBySeverity) : null
      if (key) openBySeverity[key] += 1
    }
  }
  return { rows, total: rows.length, byStatus, openBySeverity, withoutStatus: byStatus.none + byStatus.several }
}

// ---------------------------------------------------------------------------
// A status change
// ---------------------------------------------------------------------------

export interface StatusChange {
  status: Status
  note: string
  evidence: string
  /** Replace the severity tag; `''` keeps it. */
  severity?: string
  /** Replace the component tag; `''` keeps it. */
  component?: string
}

/** Why this change may not be made from these tags; `''` when it may. The tool's own sentences. */
export function changeRefusal(current: DefectTags, change: StatusChange): string {
  const allowed = NEXT_STATUS[current.status]
  if (!allowed.includes(change.status) && change.status !== current.status) {
    return (
      `a defect that is ${current.statusLabel} cannot become ${change.status}: from here it can become ` +
      `${[...allowed].sort().join(', ')}`
    )
  }
  if (change.status === 'fixed' && !change.evidence.trim()) {
    return (
      'fixed needs evidence: what changed and what proves it — a test seen red on the old code and green on ' +
      'the new, or a live run'
    )
  }
  if (change.status === 'duplicate' && !change.evidence.trim()) {
    return 'duplicate needs evidence: the canonical entry this defect duplicates (its FQN or short id)'
  }
  if (change.status === 'wontfix' && !change.note.trim()) return 'wontfix needs a note saying why'
  return ''
}

/** The entry's tags with the status swapped (and severity / component when asked); every other tag kept, in place. */
export function changedTags(tags: readonly string[], change: StatusChange): string[] {
  const swapped = new Map<string, string>()
  const asked: [string, string | undefined][] = [
    [STATUS_PREFIX, change.status],
    [SEVERITY_PREFIX, change.severity],
    [COMPONENT_PREFIX, change.component],
  ]
  for (const [prefix, value] of asked) if (value) swapped.set(prefix, `${prefix}${value}`)
  const out = tags.map((tag) => {
    const prefix = [...swapped.keys()].find((p) => tag.startsWith(p))
    return prefix ? swapped.get(prefix)! : tag
  })
  for (const tag of swapped.values()) if (!out.includes(tag)) out.push(tag)
  return [...new Set(out)]
}

/** Whether a change would leave the tags as they are — a second `## Status` section would record nothing. */
export function changesNothing(tags: readonly string[], change: StatusChange): boolean {
  const after = new Set(changedTags(tags, change))
  const before = new Set(tags)
  return after.size === before.size && [...after].every((t) => before.has(t))
}

/** The lines a status change appends to the body: what and why, never a commit or a deployment. */
export function statusSection(before: string, change: StatusChange, today: string): string {
  const lines = [`## Status ${today}: ${before} → ${change.status}`]
  if (change.note.trim()) lines.push('', change.note.trim())
  if (change.evidence.trim()) lines.push('', `Evidence: ${change.evidence.trim()}`)
  return `${lines.join('\n')}\n`
}

/** `section` after `body`, one blank line between — as `update_knowledge(append_content=)` joins them. */
export function appended(body: string, section: string): string {
  if (!body) return section
  let separator = '\n\n'
  if (body.endsWith('\n\n')) separator = ''
  else if (body.endsWith('\n')) separator = '\n'
  return body + separator + section
}

/** Today's date as the section names it — the UTC date, as the tool writes it. */
export function todayIso(now: Date): string {
  return now.toISOString().slice(0, 10)
}

/**
 * A refusal made before anything is written — the same sentence `update_defect` answers with.
 * The server's own refusals (the defect check, a moved entry, another branch) arrive as HTTP errors.
 */
export class DefectChangeRefused extends Error {}

/** What a status change sends: the tags and body together, under the hash of the read they came from. */
export interface StatusWrite {
  tags: string[]
  content: string
  expected_content_hash: string
}

/** Compose the write `update_defect` would make from this read of the entry, or refuse it. */
export function composeStatusWrite(
  read: { tags?: string[]; content?: string; content_hash?: string },
  change: StatusChange,
  today: string,
): StatusWrite {
  const tags = read.tags ?? []
  if (!tags.includes(DEFECT_TAG)) {
    throw new DefectChangeRefused('this entry is not tagged defect, so it has no defect status')
  }
  if (changesNothing(tags, change)) {
    throw new DefectChangeRefused(`this defect is already ${change.status}; nothing was written`)
  }
  const current = defectTags(tags)
  const refusal = changeRefusal(current, change)
  if (refusal) throw new DefectChangeRefused(refusal)
  return {
    tags: changedTags(tags, change),
    content: appended(read.content ?? '', statusSection(current.statusLabel, change, today)),
    expected_content_hash: read.content_hash ?? '',
  }
}
