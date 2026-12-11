import { useState, type ReactNode } from 'react'
import { ChevronRight, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { cn } from '@/lib/utils'
import type { ApiKeyInfo } from '@/types/api'
import { useDeleteRevokedApiKeys } from '../api/use-profile'

function formatDate(iso: string | null) {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric',
    hour: '2-digit', minute: '2-digit',
  })
}

// Fixed widths: the live and the revoked tables are separate elements, and only shared widths make
// their columns line up.
const COLUMNS = [
  ['Name', 'w-[20%]'], ['Prefix', 'w-[15%]'], ['Created', 'w-[22%]'], ['Last Used', 'w-[22%]'], ['Status', 'w-[13%]'],
] as const

function ApiKeyRow({ apiKey, action }: Readonly<{ apiKey: ApiKeyInfo; action?: ReactNode }>) {
  return (
    <tr className={cn('border-b last:border-0', !apiKey.is_active && 'text-muted-foreground')}>
      <td className="py-2.5 pr-2 font-medium truncate" title={apiKey.name}>{apiKey.name}</td>
      <td className="py-2.5">
        <code className="rounded bg-muted px-1.5 py-0.5 text-xs font-mono">{apiKey.key_prefix}...</code>
      </td>
      <td className="py-2.5 text-muted-foreground">{formatDate(apiKey.created_at)}</td>
      <td className="py-2.5 text-muted-foreground">{formatDate(apiKey.last_used_at)}</td>
      <td className="py-2.5">
        <Badge variant={apiKey.is_active ? 'default' : 'secondary'} className="text-xs">
          {apiKey.is_active ? 'Active' : 'Revoked'}
        </Badge>
      </td>
      <td className="py-2.5 text-right">{action}</td>
    </tr>
  )
}

/** One table for live and revoked keys alike, so the two read as the same columns. */
export function ApiKeyTable({ keys, actionFor }: Readonly<{
  keys: ApiKeyInfo[]
  actionFor?: (key: ApiKeyInfo) => ReactNode
}>) {
  return (
    // `relative`: a sideways scroller clips its absolutely positioned (sr-only) descendants only
    // when it is their containing block; otherwise they push the page sideways on a phone.
    <div className="relative overflow-x-auto">
      <table className="w-full min-w-[640px] table-fixed text-sm">
        <colgroup>
          {COLUMNS.map(([c, width]) => <col key={c} className={width} />)}
          <col className="w-[8%]" />
        </colgroup>
        <thead>
          <tr className="border-b text-left">
            {COLUMNS.map(([c]) => <th key={c} className="pb-2 font-medium text-muted-foreground">{c}</th>)}
            <th className="pb-2 font-medium text-muted-foreground sr-only">Actions</th>
          </tr>
        </thead>
        <tbody>
          {keys.map((k) => <ApiKeyRow key={k.id} apiKey={k} action={actionFor?.(k)} />)}
        </tbody>
      </table>
    </div>
  )
}

function DeleteRevokedButton({ count }: Readonly<{ count: number }>) {
  const [open, setOpen] = useState(false)
  const deleteRevoked = useDeleteRevokedApiKeys()
  const plural = count === 1 ? 'key' : 'keys'
  const confirm = () => deleteRevoked.mutate(undefined, {
    onSuccess: ({ deleted }) => {
      setOpen(false)
      toast.success(`Deleted ${deleted} revoked ${deleted === 1 ? 'key' : 'keys'}`)
    },
    onError: () => toast.error('Failed to delete revoked keys'),
  })
  return (
    <>
      <Button variant="ghost" size="sm" className="text-destructive hover:text-destructive" onClick={() => setOpen(true)}>
        <Trash2 className="h-3.5 w-3.5 mr-1" />
        Delete revoked keys
      </Button>
      <ConfirmDialog
        open={open} onOpenChange={setOpen} onConfirm={confirm} isPending={deleteRevoked.isPending}
        title={`Delete ${count} revoked ${plural}?`}
        description="They no longer sign anyone in. Their names and last-used dates go with them; active keys stay."
        reversibilityNote="This cannot be undone."
      />
    </>
  )
}

/** Revoked keys, folded away under the live ones; open on request, deletable with Profile · Edit. */
export function RevokedApiKeys({ keys, canManage }: Readonly<{ keys: ApiKeyInfo[]; canManage: boolean }>) {
  const [open, setOpen] = useState(false)
  if (keys.length === 0) return null
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <Button variant="ghost" size="sm" className="-ml-2 text-muted-foreground" aria-expanded={open} onClick={() => setOpen(!open)}>
          <ChevronRight className={cn('h-3.5 w-3.5 mr-1 shrink-0 transition-transform', open && 'rotate-90')} />
          Revoked keys ({keys.length})
        </Button>
        {open && canManage && <DeleteRevokedButton count={keys.length} />}
      </div>
      {open && <ApiKeyTable keys={keys} />}
    </div>
  )
}
