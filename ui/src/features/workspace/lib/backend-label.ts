import type { TaskBackendProvider } from '@/types/api'


// Each agent CLI by the name its maker gives it — the words the reader
// installed it under, not an identifier of ours.
export const BACKEND_LABEL: Record<TaskBackendProvider, string> = {
  'claude-code': 'Claude Code',
  codex: 'Codex',
  gemini: 'Gemini CLI',
}


/** Narrow an opaque ``backend_config.provider`` value to the known set
 *  without an unsafe cast. Future runners that this UI doesn't recognise
 *  fall through to the raw-string fallback in the caller. */
export function isKnownBackendProvider(value: unknown): value is TaskBackendProvider {
  return typeof value === 'string' && value in BACKEND_LABEL
}
