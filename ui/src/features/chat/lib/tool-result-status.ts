import { isCouncilHookNotice } from '@/lib/council-hook-notice'
import type { ToolCallInfo } from '../types'


/** A finished call's status, from what the client reported and the text the call returned. */
export function toolResultStatus(isError: boolean, content: string): ToolCallInfo['status'] {
  if (isCouncilHookNotice(isError, content)) return 'council-notice'
  return isError ? 'error' : 'completed'
}
