import type { TaskStatus } from '@/types/api'
import { STATUS_VISUAL } from './status-visual'

// The six-step forward lifecycle and its index, shared by LifecycleStrip, the
// status badge and the task detail page. Kept out of the component files so
// they export only components (Fast Refresh). A step is named by the same word
// as the status it stands for — read from STATUS_VISUAL, not restated.

export interface LifecycleCell {
  status: TaskStatus
  label: string
}


const FORWARD_STATUSES: readonly TaskStatus[] = [
  'created',
  'analyzing',
  'active',
  'submitted',
  'completed',
  'archived',
]


export const FORWARD_CHAIN: readonly LifecycleCell[] = FORWARD_STATUSES.map((status) => ({
  status,
  label: STATUS_VISUAL[status].label,
}))


export const FORWARD_INDEX: Record<TaskStatus, number> = {
  created: 0,
  analyzing: 1,
  active: 2,
  submitted: 3,
  completed: 4,
  archived: 5,
  abandoned: -1,
  deleted: -1,
}
