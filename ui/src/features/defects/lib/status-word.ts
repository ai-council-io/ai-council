import type { Status } from './defect-register'

/** A status as a person reads it — on a button, in the panel, in the history of a defect. */
export const STATUS_WORD: Record<Status, string> = {
  open: 'Open',
  'in-progress': 'In progress',
  fixed: 'Fixed',
  wontfix: "Won't fix",
  duplicate: 'Duplicate',
}

/** The same word inside a sentence; a value outside the vocabulary (`none`, `several`) says what it is. */
export function statusPhrase(status: string): string {
  if (status in STATUS_WORD) return STATUS_WORD[status as Status].toLowerCase()
  if (status === 'none') return 'no status'
  if (status === 'several') return 'several statuses'
  return status
}
