import { Loader2, LogIn, Snowflake, Sparkles, Users } from 'lucide-react'
import { toast } from 'sonner'
import { extractApiError } from '@/lib/api-errors'
import { useAuth } from '@/features/auth'
import { MessageBubble } from './MessageBubble'
import { useSharedConversation } from '../api/use-shared-conversation'
import { useImportSharedConversation } from '../api/use-conversations'

/**
 * @not-routed: rendered OUTSIDE the router by `app/App.tsx`, because a public
 * snapshot must open without the app shell, the sidebar or a session.
 *
 * Public, read-only view of a link-shared conversation snapshot (migration
 * 025). Rendered OUTSIDE the app's auth gate (see `app/App.tsx`), so it reads
 * the token straight from the URL and navigates with full-page assignments
 * rather than the router. Anonymous viewers can only read; signed-in users
 * can import an editable copy.
 */

function tokenFromLocation(): string {
  const match = /^\/shared\/([^/?#]+)/.exec(window.location.pathname)
  return match ? decodeURIComponent(match[1]) : ''
}

export function SharedConversationPage() {
  const token = tokenFromLocation()
  const { isAuthenticated } = useAuth()
  const { data, isLoading, isError } = useSharedConversation(token)
  const importConversation = useImportSharedConversation(undefined)

  const handleImport = () => {
    importConversation.mutate(token, {
      onSuccess: (conv) => {
        window.location.assign(`/projects/${conv.project_id}/chat/${conv.id}`)
      },
      // The server says why — no AI Chat · Edit on that project, a revoked link.
      onError: (err) => toast.error(extractApiError(err, 'Could not import this conversation')),
    })
  }

  return (
    // Own scroll container: the app sets `html, body { overflow: hidden }` for
    // the in-app SPA (absolute inset-0 + internal scrollers), so this public
    // page — rendered outside that layout — can't rely on document scroll. Fill
    // the viewport and scroll internally (the sticky header sticks within it).
    <div className="h-dvh overflow-y-auto bg-muted/20 pb-[env(safe-area-inset-bottom)] text-foreground">
      {/* Top bar — brand + import CTA */}
      <header className="sticky top-0 z-10 border-b border-border/60 bg-background/80 pt-[env(safe-area-inset-top)] backdrop-blur">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-3 px-4 py-3">
          <a href="/" className="flex items-center gap-2 text-sm font-semibold">
            <Sparkles className="h-4 w-4 text-primary" />
            AI Council
          </a>
          {isAuthenticated ? (
            <button
              type="button"
              onClick={handleImport}
              disabled={importConversation.isPending || !data}
              className="flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:opacity-60"
            >
              {importConversation.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              Import a copy
            </button>
          ) : (
            <a
              href="/"
              className="flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <LogIn className="h-4 w-4" /> Sign in to import
            </a>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-3xl px-4 py-8">
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-24 text-muted-foreground">
            <Loader2 className="h-5 w-5 animate-spin" /> Loading shared conversation…
          </div>
        ) : isError || !data ? (
          <div className="rounded-xl border border-border/60 bg-card p-10 text-center">
            <p className="text-lg font-medium">Conversation not found</p>
            <p className="mt-1 text-sm text-muted-foreground">
              This share link is invalid or has been removed.
            </p>
            <a
              href="/"
              className="mt-4 inline-block text-sm font-medium text-primary hover:underline"
            >
              Go to AI Council →
            </a>
          </div>
        ) : (
          <>
            {/* Snapshot header */}
            <div className="mb-6 rounded-xl border border-border/60 bg-card p-5">
              <h1 className="text-xl font-semibold tracking-tight">
                {data.conversation.title || 'Untitled chat'}
              </h1>
              <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <span className="inline-flex items-center gap-1">
                  <Snowflake className="h-3.5 w-3.5 text-sky-500" />
                  Frozen snapshot
                </span>
                {data.conversation.shared_by_email && (
                  <span className="inline-flex items-center gap-1">
                    <Users className="h-3.5 w-3.5" />
                    shared by {data.conversation.shared_by_email}
                  </span>
                )}
              </div>
              {!isAuthenticated && (
                <p className="mt-3 rounded-lg bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
                  You&rsquo;re viewing a read-only copy. Sign in to import your own
                  editable version and keep the conversation going.
                </p>
              )}
            </div>

            {/* Transcript */}
            <div className="space-y-4">
              {data.messages.length === 0 ? (
                <p className="py-10 text-center text-sm text-muted-foreground">
                  This conversation has no messages yet.
                </p>
              ) : (
                data.messages.map((msg, i) => <MessageBubble key={i} message={msg} />)
              )}
            </div>

            <footer className="mt-10 border-t border-border/60 pt-4 text-center text-xs text-muted-foreground/70">
              Read-only snapshot shared via AI Council
            </footer>
          </>
        )}
      </main>
    </div>
  )
}
