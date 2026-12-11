import { useState } from 'react'
import { Link } from 'react-router'
import { ArrowRight, Sparkles, X } from 'lucide-react'

// One-time product-transition CTA steering analysis-tool users to the new
// agentic Workspace (T13.3). Dismissal persists in localStorage so it never
// nags twice. Styled as a "system announcement strip" in the app's
// forensic-instrument family — a primary-hued directional sweep, a left
// accent rail, a mono uppercase tag with a ●-pulse (echoing the status-dot
// vocabulary used across the app) — not a generic marketing hero.
const DISMISS_KEY = 'ai-council-workspace-cta-dismissed'

function readDismissed(): boolean {
  try {
    return localStorage.getItem(DISMISS_KEY) === '1'
  } catch {
    return false
  }
}

export function WorkspaceCtaBanner() {
  const [dismissed, setDismissed] = useState(readDismissed)
  if (dismissed) return null

  const handleDismiss = () => {
    try {
      localStorage.setItem(DISMISS_KEY, '1')
    } catch {
      // Private-mode / storage-disabled: hide for this session anyway.
    }
    setDismissed(true)
  }

  return (
    <div
      role="region"
      aria-label="Try the new Workspace"
      className="relative overflow-hidden rounded-lg border border-primary/25
                 bg-gradient-to-r from-primary/10 via-primary/5 to-transparent
                 animate-in fade-in slide-in-from-top-2 duration-500"
    >
      {/* Left accent rail — the instrument 'this channel is live' marker. */}
      <span aria-hidden="true" className="absolute inset-y-0 left-0 w-1 bg-primary" />

      <div className="relative flex flex-wrap items-center gap-x-5 gap-y-3 py-3.5 pl-5 pr-12 sm:pr-14">
        <span
          aria-hidden="true"
          className="hidden h-9 w-9 shrink-0 items-center justify-center rounded-md
                     border border-primary/30 bg-primary/10 text-primary sm:flex"
        >
          <Sparkles className="h-4 w-4" />
        </span>

        {/* A basis, not just flex-1: with a zero basis the row never wrapped, and on a phone the
            sentence was squeezed beside the button one word per line. Now the button takes the
            next line once the text would get less than 15rem. */}
        <div className="min-w-0 flex-1 basis-60">
          <span
            className="inline-flex items-center gap-1.5 font-mono text-[10px]
                       uppercase tracking-[0.22em] text-primary"
          >
            <span className="relative flex h-1.5 w-1.5" aria-hidden="true">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary/70" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-primary" />
            </span>
            New surface
          </span>
          <p className="mt-0.5 text-sm">
            <span className="font-semibold">Try the new Workspace</span>
            <span className="text-muted-foreground">
              {' '}— agentic task lifecycle on dev VMs: branches, merge requests, live preview.
            </span>
          </p>
        </div>

        <Link
          to="/workspace"
          className="group inline-flex shrink-0 items-center gap-1.5 rounded-md bg-primary
                     px-3.5 py-2 text-sm font-medium text-primary-foreground shadow-sm
                     transition-colors hover:bg-primary/90 focus-visible:outline-none
                     focus-visible:ring-2 focus-visible:ring-ring"
        >
          Open Workspace
          <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
        </Link>
      </div>

      <button
        type="button"
        onClick={handleDismiss}
        aria-label="Dismiss"
        className="absolute right-1.5 top-1.5 inline-flex size-10 items-center justify-center sm:right-2.5 sm:top-2.5 sm:size-7
                   rounded-md text-muted-foreground/70 transition-colors hover:bg-foreground/5
                   hover:text-foreground focus-visible:outline-none focus-visible:ring-2
                   focus-visible:ring-ring"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  )
}
