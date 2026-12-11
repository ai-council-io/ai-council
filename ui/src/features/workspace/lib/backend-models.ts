/**
 * The models the task dialog offers, per backend (T7.7).
 *
 * Index 0 is the DEFAULT selection — `claude-code` defaults to `opus`, the most
 * capable tier, since the model is sent explicitly with the task; codex and gemini
 * keep their headline tier. The lists are short on purpose: one headline tier per
 * family. Custom fine-tunes and OSS-via-base-url overrides land through the per-task
 * config-toml / settings.json the agent writes (T7.3.e / T7.4.e), not here — that
 * surface stays editable on the VM.
 *
 * ## Why this is a module and not a constant inside the dialog
 *
 * The picker renders it and the dialog's tests sweep every option it offers; a test that kept
 * its own copy of the list would go on passing for the options it remembered while another
 * shipped unchecked. No price is shown beside a model: the product keeps none (owner decision
 * 2026-10-28).
 */
import type { TaskBackendProvider } from '@/types/api'

export const BACKEND_MODELS: Readonly<Record<TaskBackendProvider, readonly string[]>> = {
  'claude-code': ['opus', 'sonnet', 'haiku'],
  codex: ['gpt-5', 'gpt-4o'],
  gemini: ['gemini-2.5-pro', 'gemini-2.5-flash'],
} as const

export function defaultModelFor(provider: TaskBackendProvider): string {
  return BACKEND_MODELS[provider][0]
}
