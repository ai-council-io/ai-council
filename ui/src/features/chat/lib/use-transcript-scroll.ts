/**
 * How the chat transcript scrolls: stick to the newest message, fetch older
 * ones when the reader walks up to the top, and hold their place when those
 * older ones land above them.
 *
 * It lives here rather than inside `ChatPage` because the three behaviours
 * interact, and the interaction is where the defects are. One of them was
 * found only in a real browser: the anchor is restored in a LAYOUT effect, and
 * React runs passive effects after it in the same commit — so an auto-scroll
 * effect reading "is a page landing?" from the anchor saw it already cleared,
 * read the longer list as a new message at the bottom, and threw the reader
 * out of the history they had just asked for. The ownership here is what makes
 * that case expressible as a test: jsdom has no geometry, but a test can give
 * an element whatever `scrollHeight` it wants.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'

/** Distance from the top at which the next page is fetched (px). */
export const LOAD_EARLIER_WITHIN = 120
/** Distance from the bottom still counted as "reading the newest" (px). */
export const STICK_TO_BOTTOM_WITHIN = 100

export interface TranscriptScrollOptions {
  /** The scrolling element — the one with `overflow-y-auto`. */
  scrollRef: React.RefObject<HTMLElement | null>
  /** The element whose growth means new content (for the ResizeObserver). */
  contentRef: React.RefObject<HTMLElement | null>
  /** How many messages are rendered; its growth is what the hook reacts to. */
  itemCount: number
  /** Whether older rows exist above the loaded window. */
  hasMoreBefore: boolean
  /** Pulls one more page of older rows in. */
  loadEarlier: () => void | Promise<void>
  /** A turn is streaming here — the reader is watching the newest message. */
  streaming?: boolean
  /** Switching conversations starts at the bottom again. */
  conversationId?: string
}

export interface TranscriptScroll {
  /** Ask for one more page of older rows, holding the reader's place. */
  requestEarlier: () => void
}

export function useTranscriptScroll({
  scrollRef, contentRef, itemCount, hasMoreBefore, loadEarlier,
  streaming = false, conversationId,
}: TranscriptScrollOptions): TranscriptScroll {
  const stickToBottomRef = useRef(true)
  // How far the reader was from the BOTTOM when a page was asked for. Non-null
  // means a page is in flight: the in-flight guard and the measurement the
  // view is restored from, in one value.
  const anchorRef = useRef<number | null>(null)
  const prevCountRef = useRef(itemCount)

  const scrollToBottom = useCallback(() => {
    if (!stickToBottomRef.current) return
    // While a page of older rows is landing the content grows at the TOP;
    // scrolling to the bottom then throws the reader out of the history they
    // just asked for. The anchor effect restores their place instead.
    if (anchorRef.current !== null) return
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [scrollRef])

  const requestEarlier = useCallback(() => {
    const el = scrollRef.current
    if (!el || anchorRef.current !== null) return
    anchorRef.current = el.scrollHeight - el.scrollTop
    void loadEarlier()
  }, [scrollRef, loadEarlier])

  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const onUserScroll = () => {
      stickToBottomRef.current =
        el.scrollHeight - el.scrollTop - el.clientHeight < STICK_TO_BOTTOM_WITHIN
      // Near the top with more above: fetch it before the reader reaches the
      // edge, so scrolling up simply continues.
      if (hasMoreBefore && el.scrollTop < LOAD_EARLIER_WITHIN) requestEarlier()
    }
    el.addEventListener('scroll', onUserScroll, { passive: true })
    el.addEventListener('wheel', onUserScroll, { passive: true })
    el.addEventListener('touchmove', onUserScroll, { passive: true })
    return () => {
      el.removeEventListener('scroll', onUserScroll)
      el.removeEventListener('wheel', onUserScroll)
      el.removeEventListener('touchmove', onUserScroll)
    }
  }, [scrollRef, hasMoreBefore, requestEarlier])

  // Hold the reader where they were when older rows land above them; without
  // this the view jumps by the height of whatever arrived.
  useLayoutEffect(() => {
    const el = scrollRef.current
    const anchor = anchorRef.current
    if (!el || anchor === null) return
    // A re-render that grew nothing is not the page landing — keep waiting.
    if (el.scrollHeight <= anchor) return
    el.scrollTop = el.scrollHeight - anchor
    anchorRef.current = null
    // Account for this growth HERE: the auto-scroll effect below is a passive
    // one, and React runs it AFTER this layout effect in the same commit. It
    // would otherwise find the anchor cleared, read the longer list as a new
    // message at the bottom, and undo the restore.
    prevCountRef.current = itemCount
  }, [scrollRef, itemCount])

  useEffect(() => {
    const content = contentRef.current
    if (!content) return
    const observer = new ResizeObserver(() => scrollToBottom())
    observer.observe(content)
    return () => observer.disconnect()
  }, [contentRef, scrollToBottom])

  useEffect(() => {
    // Growth at the TOP is a page of history landing, and jumping the reader
    // to the newest message is the opposite of what they asked for — the
    // anchor effect above owns that case.
    if (itemCount !== prevCountRef.current && anchorRef.current === null) {
      stickToBottomRef.current = true
      scrollToBottom()
    }
    prevCountRef.current = itemCount
  }, [itemCount, scrollToBottom])

  useEffect(() => {
    stickToBottomRef.current = true
    scrollToBottom()
  }, [conversationId, scrollToBottom])

  useEffect(() => {
    if (streaming) stickToBottomRef.current = true
  }, [streaming])

  return { requestEarlier }
}
