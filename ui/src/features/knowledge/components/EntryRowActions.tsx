import { useRef } from 'react'
import { CheckCircle2, MoreHorizontal, Pencil, RotateCcw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import type { KnowledgeItem } from '@/types/api'

interface Props {
  entry: KnowledgeItem
  onRestore?: (id: string) => void
  onApprove?: (id: string) => void
  onDelete: (id: string) => void
  onEdit: (id: string) => void
}

export function EntryRowActions({ entry, onRestore, onApprove, onEdit, onDelete }: Props) {
  const icon = 'h-8 w-8 shrink-0 p-0'
  if (entry.deleted_at) return onRestore && (
    <Button variant="ghost" className={icon} aria-label="Restore entry" onClick={() => onRestore(entry.fqn)}><RotateCcw /></Button>
  )
  if (entry.is_draft && onApprove) return <>
    <Button variant="ghost" className={icon} aria-label="Approve draft" onClick={() => onApprove(entry.fqn)}><CheckCircle2 /></Button>
    <Button variant="ghost" className={icon} aria-label="Delete draft" onClick={() => onDelete(entry.fqn)}><Trash2 /></Button>
  </>
  return <EntryMenu entry={entry} onEdit={onEdit} onDelete={onDelete} />
}

function EntryMenu({ entry, onEdit, onDelete }: Pick<Props, 'entry' | 'onEdit' | 'onDelete'>) {
  const trigger = useRef<HTMLButtonElement>(null)
  const command = useRef<((id: string) => void) | null>(null)
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" ref={trigger} className="h-8 w-8 shrink-0 p-0" aria-label={`Actions for ${entry.title}`}><MoreHorizontal /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" onCloseAutoFocus={event => {
        if (!command.current) return
        event.preventDefault()
        trigger.current?.focus()
        command.current(entry.fqn)
        command.current = null
      }}>
        <DropdownMenuItem onSelect={() => { command.current = onEdit }}><Pencil />Edit entry</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => { command.current = onDelete }}><Trash2 />Delete entry</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
