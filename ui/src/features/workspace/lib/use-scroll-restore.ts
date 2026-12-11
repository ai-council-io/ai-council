import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react'
import { useWorkspaceStore } from '@/stores/workspace-store'


// --------------------------------------------------------------------------- #
// useScrollRestore — capture + restore scroll position per key (T5.7.b).      #
//                                                                             #
// Ties a scrollable container to a `key` (typically the active task id) and  #
// makes the position survive navigation + reload.                             #
//                                                                             #
// Contract:                                                                   #
//   • Restore happens instantly (no smooth animation). See the decision note #
//     `scroll-restore-ux-decision-instant-over-smooth-t5-7-b-precedent`.     #
//   • A second restore pass at +200ms corrects layout shift from late-       #
//     loading content (tanstack-query poll resolving, image hydrate, etc).   #
//   • Capture is throttled to 250ms to keep IDB writes bounded.              #
//   • Safari bfcache is respected — `pageshow event.persisted === true`     #
//     means the browser already put us where we were; we skip our restore.  #
//   • `key === undefined` disables the hook entirely (e.g. on hub / new-    #
//     task routes where there's no task to key against).                     #
// --------------------------------------------------------------------------- #


const RESTORE_FOLLOWUP_MS = 200
const CAPTURE_THROTTLE_MS = 250


interface UseScrollRestoreOptions {
  containerRef: RefObject<HTMLElement | null>
  /** The identity that ties the scroll position to a specific tab. When it
   *  changes, restore fires for the new key. `undefined` disables the hook. */
  key: string | undefined
}


export function useScrollRestore({ containerRef, key }: UseScrollRestoreOptions): void {
  // Track whether Safari's bfcache already positioned us. Resets per mount.
  const bfcacheRestoredRef = useRef(false)

  useEffect(() => {
    function onPageShow(e: PageTransitionEvent) {
      if (e.persisted) bfcacheRestoredRef.current = true
    }
    window.addEventListener('pageshow', onPageShow)
    return () => window.removeEventListener('pageshow', onPageShow)
  }, [])

  // Restore path — useLayoutEffect so the scroll is set BEFORE paint,
  // eliminating the 0 → N flash that plain useEffect produces.
  useLayoutEffect(() => {
    if (!key) return
    const container = containerRef.current
    if (!container) return

    // Respect Safari's native bfcache restore if it fired on this mount.
    if (bfcacheRestoredRef.current) {
      bfcacheRestoredRef.current = false
      return
    }

    const persisted = useWorkspaceStore.getState().getScrollForTask(key)
    if (persisted === undefined) return

    // First pass — synchronous, before paint.
    container.scrollTop = persisted

    // Follow-up pass — handles layout shift from late-loading content.
    // User can't perceive a repeat snap at a position they're already at.
    const followup = window.setTimeout(() => {
      // Re-read from store in case capture fired between the two passes
      // (e.g. a stray scroll event changed the stored value). Use the
      // freshest value so we don't revert a user interaction.
      const latest = useWorkspaceStore.getState().getScrollForTask(key)
      if (latest !== undefined && container.scrollTop !== latest) {
        container.scrollTop = latest
      }
    }, RESTORE_FOLLOWUP_MS)

    return () => window.clearTimeout(followup)
  }, [key, containerRef])

  // Capture path — throttled scroll listener writes to the store. The
  // store in turn flows through installAutoSave's visibilitychange/
  // pagehide save to IDB (T5.7.a). No direct IDB touch here.
  useEffect(() => {
    if (!key) return
    const container = containerRef.current
    if (!container) return

    let lastFlush = 0
    let pending: number | null = null

    function flush() {
      pending = null
      lastFlush = Date.now()
      // Re-read container from the ref — it may have been replaced since
      // the listener registration if the outlet wrapper re-mounted.
      const el = containerRef.current
      if (!el || !key) return
      useWorkspaceStore.getState().setScrollForTask(key, el.scrollTop)
    }

    function onScroll() {
      const now = Date.now()
      const sinceLast = now - lastFlush
      if (sinceLast >= CAPTURE_THROTTLE_MS) {
        flush()
        return
      }
      if (pending !== null) return
      pending = window.setTimeout(flush, CAPTURE_THROTTLE_MS - sinceLast)
    }

    container.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      container.removeEventListener('scroll', onScroll)
      if (pending !== null) {
        window.clearTimeout(pending)
        // Flush the last value so we don't lose a sub-throttle scroll
        // tick when the hook unmounts (e.g. user navigates away). Use the
        // container captured at effect start — containerRef.current may
        // already point at a remounted outlet by the time cleanup runs.
        useWorkspaceStore.getState().setScrollForTask(key, container.scrollTop)
      }
    }
  }, [key, containerRef])
}
