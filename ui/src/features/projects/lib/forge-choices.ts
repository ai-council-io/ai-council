import type { ForgeConnection } from '@/types/api'
import { forgeSpec } from '@/lib/forge-providers'
import type { ProviderChoice } from '../components/forge-pickers'

// Kept out of forge-pickers.tsx so that file exports only components
// (Fast Refresh). The ProviderChoice type stays with the pickers: a
// type-only export is erased at build time and does not affect refresh.

/** One choice per connection: a forge connected through the person's own OAuth application
 *  is one choice; each installation of an App is a choice of its own. A connection to a
 *  forge this UI does not know offers nothing. */
export function choicesFromConnections(
  connections: ForgeConnection[],
): ProviderChoice[] {
  const out: ProviderChoice[] = []
  for (const c of connections) {
    const spec = forgeSpec(c.provider)
    if (spec === undefined) continue
    const installed = spec.connectStyle === 'app_installation'
    out.push({
      provider: spec.key,
      installation_id: installed ? c.installation_id : '',
      label: installed ? `${spec.key} · install ${c.installation_id}` : spec.key,
      repos_count: c.repos_count,
    })
  }
  return out
}
