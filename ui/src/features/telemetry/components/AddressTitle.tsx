import { Link } from 'react-router'
import { conventionHref } from '@/features/conventions/lib/convention-link'
import { entryHref, splitEntryAddress } from '@/features/knowledge/lib/entry-link'
import type { ResolvedAddress } from '../types/telemetry'

function addressHref({ fqn, kind }: ResolvedAddress): string | undefined {
  const [projectId] = fqn.split('::', 1)
  if (!/^[\w-]+$/.test(projectId) || !fqn.startsWith(`${projectId}::`)) return

  if (kind === 'knowledge' && splitEntryAddress(projectId, fqn)) {
    return entryHref(projectId, fqn)
  }
  if (kind === 'convention') {
    const slug = /^convention\/([^/]+)$/.exec(fqn.slice(projectId.length + 2))?.[1]
    if (slug && slug !== '.' && slug !== '..') return conventionHref(projectId, slug)
  }
}

export function AddressTitle({ named, address }: { named: ResolvedAddress; address: string }) {
  const to = addressHref(named)
  const label = named.title || address
  const title = `${label}\n${address}`
  const className = 'truncate max-w-[42ch]'
  return to ? (
    <Link className={`${className} text-primary underline underline-offset-2`} title={title} to={to}>
      {label}
    </Link>
  ) : (
    <span className={className} title={title}>{label}</span>
  )
}
