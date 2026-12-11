// The two things every forge row does that are not drawn: start a connect, and print when a
// connection was made. Kept out of the component modules so those export components only.
import { toast } from 'sonner'

import { extractApiError } from '@/lib/api-errors'
import type { ForgeProvider } from '@/types/api'

import { startForgeFlow } from '../api/use-forges'

export function formatConnectedAt(seconds: number): string {
  if (!seconds) return '—'
  const d = new Date(seconds * 1000)
  // Short ISO-ish, fits next to mono IDs. YYYY-MM-DD.
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`
}

export async function startConnect(provider: ForgeProvider) {
  // Two-step: authenticated GET to api-gateway returns ``{authorize_url}``; we then drive a
  // top-level browser navigation to the provider's authorize / install page. The provider sends
  // the user back to /api/v1/auth/forge/{provider}/callback (public on api-gateway).
  try {
    await startForgeFlow(provider)
  } catch (err) {
    const message = extractApiError(err, 'unknown error')
    toast.error(`Failed to start ${provider} connect: ${message}`)
  }
}
