// --------------------------------------------------------------------------- #
// mr-visual — how a merge request's forge-side state reads in the workspace.  #
//                                                                             #
// The forge may answer with a state outside this vocabulary; it reads as      #
// `unknown`, neutral, and the raw word stays in the badge's tooltip, which is #
// the reader's source of truth for what the forge actually said.              #
// --------------------------------------------------------------------------- #


export type MrState = 'open' | 'merged' | 'closed' | 'unknown'


export function mrState(raw: string | undefined): MrState {
  if (raw === 'open' || raw === 'merged') return raw
  if (raw === 'closed' || raw === 'locked') return 'closed'
  return 'unknown'
}


/** Text and border colour per state — the app's own: sky for waiting, emerald for done. */
export const MR_TONE: Record<MrState, string> = {
  open: 'border-sky-500/30 text-sky-700 dark:text-sky-400',
  merged: 'border-emerald-500/30 text-emerald-700 dark:text-emerald-400',
  closed: 'border-border text-muted-foreground',
  unknown: 'border-border text-muted-foreground',
}
