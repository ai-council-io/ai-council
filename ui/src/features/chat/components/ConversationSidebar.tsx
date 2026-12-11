import { useRef, useState } from 'react'
import { NavLink, useNavigate } from 'react-router'
import {
  Loader2,
  MessageSquarePlus,
  MessagesSquare,
  MoreHorizontal,
  Pencil,
  Share2,
  Trash2,
  Users,
} from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { cn } from '@/lib/utils'
import { toast } from 'sonner'
import {
  useConversations,
  useCreateConversation,
  useDeleteConversation,
  useRenameConversation,
  type Conversation,
} from '../api/use-conversations'
import { ShareDialog } from './ShareDialog'

interface ConversationSidebarProps {
  projectId: string
  activeConversationId: string | undefined
  /** `chat:edit` (or the owner's bypass): start, rename, share and delete
   *  conversations. Without it the list is for reading (ADR-120). */
  canWrite: boolean
}

/** Compact relative timestamp ("just now", "3m", "2h", "5d", or a date). */
function timeAgo(epochSeconds: number): string {
  if (!epochSeconds) return ''
  const diffMs = Date.now() - epochSeconds * 1000
  const min = Math.floor(diffMs / 60_000)
  if (min < 1) return 'just now'
  if (min < 60) return `${min}m`
  const hr = Math.floor(min / 60)
  if (hr < 24) return `${hr}h`
  const day = Math.floor(hr / 24)
  if (day < 7) return `${day}d`
  return new Date(epochSeconds * 1000).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
  })
}

function ConversationRow({
  conversation,
  projectId,
  isEditing,
  canWrite,
  onStartEdit,
  onStopEdit,
  onShare,
  onDelete,
}: Readonly<{
  conversation: Conversation
  projectId: string
  isEditing: boolean
  canWrite: boolean
  onStartEdit: () => void
  onStopEdit: () => void
  onShare: () => void
  onDelete: () => void
}>) {
  const rename = useRenameConversation(projectId)
  const [draft, setDraft] = useState(conversation.title)
  const inputRef = useRef<HTMLInputElement>(null)

  const commit = () => {
    const next = draft.trim()
    if (next && next !== conversation.title) {
      rename.mutate({ id: conversation.id, title: next })
    }
    onStopEdit()
  }

  return (
    <div className="group relative">
      <NavLink
        to={`/projects/${projectId}/chat/${conversation.id}`}
        className={({ isActive }) =>
          cn(
            'flex flex-col gap-0.5 rounded-lg border-l-2 py-2 pl-3 pr-9 transition-colors',
            isActive
              ? 'border-primary bg-muted'
              : 'border-transparent hover:bg-muted/50',
          )
        }
        onClick={(e) => {
          if (isEditing) e.preventDefault()
        }}
      >
        {isEditing ? (
          <input
            ref={inputRef}
            autoFocus
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={commit}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commit()
              if (e.key === 'Escape') onStopEdit()
            }}
            onClick={(e) => e.preventDefault()}
            className="w-full rounded border border-input bg-background px-1.5 py-0.5 text-sm outline-none focus:ring-1 focus:ring-ring"
          />
        ) : (
          <span className="truncate text-sm font-medium text-foreground">
            {conversation.title || 'Untitled chat'}
          </span>
        )}
        <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <span>{timeAgo(conversation.updated_at)}</span>
          {conversation.shared_by_email && (
            <span className="inline-flex items-center gap-1 truncate text-sky-600 dark:text-sky-400">
              <Users className="h-3 w-3 shrink-0" />
              <span className="truncate">{conversation.shared_by_email}</span>
            </span>
          )}
        </span>
      </NavLink>

      {canWrite && !isEditing && (
        <div className="absolute right-1 top-1.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label="Conversation actions"
                className="rounded-md p-1.5 text-muted-foreground hover:bg-background hover:text-foreground"
              >
                <MoreHorizontal className="h-4 w-4" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-40">
              <DropdownMenuItem onClick={onStartEdit}>
                <Pencil className="mr-2 h-3.5 w-3.5" /> Rename
              </DropdownMenuItem>
              <DropdownMenuItem onClick={onShare}>
                <Share2 className="mr-2 h-3.5 w-3.5" /> Share
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                onClick={onDelete}
                className="text-destructive focus:text-destructive"
              >
                <Trash2 className="mr-2 h-3.5 w-3.5" /> Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
    </div>
  )
}

export function ConversationSidebar({
  projectId,
  activeConversationId,
  canWrite,
}: Readonly<ConversationSidebarProps>) {
  const navigate = useNavigate()
  const { data, isLoading, isError } = useConversations(projectId)
  const createConversation = useCreateConversation(projectId)
  const deleteConversation = useDeleteConversation(projectId)

  const [editingId, setEditingId] = useState<string | null>(null)
  const [shareTarget, setShareTarget] = useState<Conversation | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Conversation | null>(null)

  const conversations = data?.conversations ?? []

  const handleNewChat = () => {
    createConversation.mutate(undefined, {
      onSuccess: (conv) => navigate(`/projects/${projectId}/chat/${conv.id}`),
      onError: () => toast.error('Could not start a new chat'),
    })
  }

  const handleConfirmDelete = () => {
    if (!deleteTarget) return
    const wasActive = deleteTarget.id === activeConversationId
    deleteConversation.mutate(deleteTarget.id, {
      onSuccess: () => {
        if (wasActive) navigate(`/projects/${projectId}/chat`)
      },
      onError: () => toast.error('Could not delete conversation'),
      onSettled: () => setDeleteTarget(null),
    })
  }

  return (
    <aside className="flex h-full w-full shrink-0 flex-col bg-card/30 md:w-72 md:border-r md:border-border/60">
      {canWrite && (
      <div className="p-3">
        <button
          type="button"
          onClick={handleNewChat}
          disabled={createConversation.isPending}
          className={cn(
            'flex w-full items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2',
            'text-sm font-medium text-primary-foreground shadow-sm',
            'transition-colors hover:bg-primary/90 disabled:opacity-60',
          )}
        >
          {createConversation.isPending ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <MessageSquarePlus className="h-4 w-4" />
          )}
          New chat
        </button>
      </div>
      )}

      <nav className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2 pb-3">
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading…
          </div>
        ) : isError ? (
          <p className="px-3 py-8 text-center text-sm text-destructive">
            Failed to load conversations
          </p>
        ) : conversations.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
            <MessagesSquare className="h-6 w-6 text-muted-foreground/50" />
            <p className="text-sm text-muted-foreground">No conversations yet</p>
            <p className="text-xs text-muted-foreground/70">
              Start one to keep a searchable history.
            </p>
          </div>
        ) : (
          conversations.map((c) => (
            <ConversationRow
              key={c.id}
              conversation={c}
              projectId={projectId}
              isEditing={editingId === c.id}
              canWrite={canWrite}
              onStartEdit={() => setEditingId(c.id)}
              onStopEdit={() => setEditingId(null)}
              onShare={() => setShareTarget(c)}
              onDelete={() => setDeleteTarget(c)}
            />
          ))
        )}
      </nav>

      <ShareDialog
        conversationId={shareTarget?.id ?? null}
        conversationTitle={shareTarget?.title ?? ''}
        open={Boolean(shareTarget)}
        onOpenChange={(open) => !open && setShareTarget(null)}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        title="Delete conversation?"
        itemName={deleteTarget?.title || 'Untitled chat'}
        description="This permanently deletes the conversation and its messages."
        confirmLabel="Delete"
        onConfirm={handleConfirmDelete}
        isPending={deleteConversation.isPending}
      />
    </aside>
  )
}
