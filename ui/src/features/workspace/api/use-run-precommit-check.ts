import { useMutation } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

export interface PreCommitCheckResult {
  /** Process exit code (0 = clean; non-zero = findings; 124 = timed out). */
  exit_code: number
  /** Combined stdout+stderr from the check. */
  output: string
}

/**
 * Run the resolved pre-commit command on the task's VM (T8.2.d.2.e).
 *
 * POSTs the already-resolved shell command (task override ?? project default,
 * see `resolvePrecommitConfig`) to the ownership-gated endpoint. A non-zero
 * `exit_code` is a normal result (lint/test findings), NOT an error — only
 * transport / 4xx-5xx failures reject the mutation. No cache invalidation:
 * the result is advisory and lives in component-local state.
 */
export function useRunPreCommitCheck(taskId: string) {
  return useMutation<PreCommitCheckResult, Error, string>({
    mutationFn: async (command: string) => {
      const { data } = await apiClient.post<PreCommitCheckResult>(
        `/tasks/${taskId}/precommit-check`,
        { command },
      )
      return data
    },
  })
}
