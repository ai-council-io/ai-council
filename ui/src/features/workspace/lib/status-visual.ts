import type { TaskStatus } from '@/types/api'

// --------------------------------------------------------------------------- #
// status-visual — the label and colour of each task lifecycle state.          #
//                                                                             #
// One table for every surface that shows a task's status — the workspace hub, #
// its task list, the task page and the project dashboard's "Active work" card #
// — so a task never reads one way in one place and another way in the next.   #
// The colours are the ones the rest of the app uses for the same meanings:    #
// amber for work in progress, emerald for done, muted for what has ended.     #
// --------------------------------------------------------------------------- #


export type StatusTone = 'working' | 'waiting' | 'done' | 'ended'


export interface StatusVisual {
  label: string
  tone: StatusTone
}


export const STATUS_VISUAL: Record<TaskStatus, StatusVisual> = {
  created: { label: 'Created', tone: 'waiting' },
  analyzing: { label: 'Analyzing', tone: 'working' },
  active: { label: 'Active', tone: 'working' },
  submitted: { label: 'Submitted', tone: 'waiting' },
  completed: { label: 'Completed', tone: 'done' },
  archived: { label: 'Archived', tone: 'ended' },
  abandoned: { label: 'Abandoned', tone: 'ended' },
  deleted: { label: 'Deleted', tone: 'ended' },
}


/** Text colour of a tone. */
export const TONE_TEXT: Record<StatusTone, string> = {
  working: 'text-amber-700 dark:text-amber-400',
  waiting: 'text-sky-700 dark:text-sky-400',
  done: 'text-emerald-700 dark:text-emerald-400',
  ended: 'text-muted-foreground',
}


/** Fill of the small dot drawn before a status. */
export const TONE_DOT: Record<StatusTone, string> = {
  working: 'bg-amber-500',
  waiting: 'bg-sky-500',
  done: 'bg-emerald-500',
  ended: 'bg-muted-foreground/50',
}
