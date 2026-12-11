import type { KnowledgeItem } from '@/types/api'

/**
 * HK-D25's two states, said where a person reads an entry (rule 8): its writer's branch was not measured,
 * or it is held until its branch is established. The agent surfaces say the same in the same words
 * (mcp-server `tools/line_marks.py`). The page offers no action: HK-D25 leaves knowledge management to
 * the system and the agent.
 */

type LineMarked = Pick<KnowledgeItem, 'line_unmeasured' | 'held_reason'>

export interface LineBadge {
  kind: 'held' | 'unmeasured'
  label: string
  /** The reason, for the badge's tooltip. */
  reason: string
}

/** The listing badge, or null. A held entry is named as held first, as the agent listing does. */
export function lineBadge(entry: LineMarked): LineBadge | null {
  const held = (entry.held_reason ?? '').trim()
  if (held) return { kind: 'held', label: 'held', reason: held }
  const unmeasured = (entry.line_unmeasured ?? '').trim()
  if (unmeasured) return { kind: 'unmeasured', label: 'branch not measured', reason: unmeasured }
  return null
}

/** Where Council put an entry whose writer's branch was not measured — the agent's sentence, without its reason. */
export const UNMEASURED_PLACEMENT =
  'AI Council placed it as knowledge of the project rather than on a branch: it may hold only on the branch its writer worked on.'

/** What being held means — the agent's sentence (`line_marks.fmt_held`). */
export const HELD_MEANING =
  'Saved and kept, never deleted, but not knowledge yet: agents are not given it and listings leave it out unless asked, until its branch is established.'
