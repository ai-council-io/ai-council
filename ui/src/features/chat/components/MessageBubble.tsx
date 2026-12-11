import { memo, useState, useCallback, useEffect, useRef } from 'react'
import { Markdown } from '@/components/common/Markdown'
import { cn } from '@/lib/utils'
import { Check, Copy, Download, User, BrainCircuit, Loader2 } from 'lucide-react'
import { ToolCallsSummary } from './ToolCallBlock'
import { WorkingNotes } from './WorkingNotes'
import type { ArtifactAttachment, ChatMessage } from '../types'
import { IMAGE_MIME_TYPES, isImageAttachment } from '../types'
import { formatFileSize, getFileIcon } from '../utils/attachment-utils'
import { downloadArtifact, fetchArtifactBlobUrl } from '../api/download-artifact'

const isImageArtifact = (a: ArtifactAttachment) => IMAGE_MIME_TYPES.has(a.mimeType)

interface MessageBubbleProps {
  message: ChatMessage
  /** When true, this bubble shows streaming content (no copy button, etc.) */
  isStreaming?: boolean
  /** Conversation the bubble belongs to — required to download artifacts. */
  conversationId?: string
}

/**
 * An image artifact shown inline. The bytes are fetched once through the
 * owner-authenticated endpoint (a raw `<img src>` to it would 401) and wrapped
 * in a blob URL that is revoked on unmount. While loading, a quiet skeleton
 * holds the space; if the fetch fails, the caller's download chip is the
 * fallback (this returns null). Clicking the image saves the file.
 */
function ArtifactImage({
  artifact,
  conversationId,
  onDownload,
  onError,
}: {
  artifact: ArtifactAttachment
  conversationId: string
  onDownload: (art: ArtifactAttachment) => void
  /** Stable callback — it is an effect dependency, so an inline arrow here
   *  would re-fetch the image on every parent (streaming) re-render. */
  onError: (artifactId: string) => void
}) {
  const [url, setUrl] = useState<string | null>(null)
  const [broken, setBroken] = useState(false)
  const { artifactId } = artifact

  useEffect(() => {
    let revoked = false
    let objectUrl: string | null = null
    fetchArtifactBlobUrl(conversationId, artifactId)
      .then((u) => {
        if (revoked) {
          URL.revokeObjectURL(u)
          return
        }
        objectUrl = u
        setUrl(u)
      })
      .catch((err) => {
        console.warn('[chat] artifact image load failed', err)
        setBroken(true)
        onError(artifactId)
      })
    return () => {
      revoked = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [conversationId, artifactId, onError])

  if (broken) return null

  return (
    <figure className="m-0 flex flex-col gap-1">
      <button
        type="button"
        onClick={() => onDownload(artifact)}
        aria-label={`Download ${artifact.filename}`}
        className="group relative block overflow-hidden rounded-lg border border-border bg-background/60 transition-colors hover:border-primary/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        {url ? (
          <img
            src={url}
            alt={artifact.filename}
            className="max-h-72 w-auto max-w-full object-contain"
          />
        ) : (
          <div className="flex h-40 w-56 items-center justify-center bg-muted/40 motion-safe:animate-pulse">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground motion-reduce:hidden" />
          </div>
        )}
        <span className="pointer-events-none absolute right-1.5 top-1.5 flex items-center gap-1 rounded-md bg-background/80 px-1.5 py-0.5 text-[10px] text-muted-foreground opacity-0 backdrop-blur-sm transition-opacity group-hover:opacity-100">
          <Download className="h-3 w-3" /> Save
        </span>
      </button>
      <figcaption className="truncate text-[10px] text-muted-foreground">
        {artifact.filename}
        {artifact.size > 0 ? ` · ${formatFileSize(artifact.size)}` : ''}
      </figcaption>
    </figure>
  )
}

/**
 * Artifacts the agent produced this turn. Image artifacts (e.g. a tool-result
 * screenshot) render as inline thumbnails the user can view directly; every
 * other file renders as an actionable card (icon · name · size · download) —
 * the read-only chat's way to hand the user something to take with them.
 * Clicking either saves the file.
 */
function ArtifactDownloads({
  artifacts,
  conversationId,
}: {
  artifacts: ArtifactAttachment[]
  conversationId: string
}) {
  const [busyId, setBusyId] = useState<string | null>(null)
  const [failedId, setFailedId] = useState<string | null>(null)
  // Image artifacts whose blob fetch failed fall back to a download chip.
  const [brokenImages, setBrokenImages] = useState<Set<string>>(() => new Set())
  const mounted = useRef(true)
  useEffect(() => () => { mounted.current = false }, [])

  const handleDownload = useCallback(
    async (art: ArtifactAttachment) => {
      setBusyId(art.artifactId)
      setFailedId(null)
      try {
        await downloadArtifact(conversationId, art.artifactId, art.filename)
      } catch (err) {
        console.warn('[chat] artifact download failed', err)
        if (mounted.current) setFailedId(art.artifactId)
      } finally {
        if (mounted.current) setBusyId((id) => (id === art.artifactId ? null : id))
      }
    },
    [conversationId],
  )

  const markBroken = useCallback((id: string) => {
    if (mounted.current) setBrokenImages((s) => new Set(s).add(id))
  }, [])

  const handleDownloadVoid = useCallback(
    (art: ArtifactAttachment) => void handleDownload(art),
    [handleDownload],
  )

  const images = artifacts.filter(
    (a) => isImageArtifact(a) && !brokenImages.has(a.artifactId),
  )
  const files = artifacts.filter(
    (a) => !isImageArtifact(a) || brokenImages.has(a.artifactId),
  )

  return (
    <div className="mt-3 flex flex-col gap-2">
      {images.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {images.map((art) => (
            <ArtifactImage
              key={art.artifactId}
              artifact={art}
              conversationId={conversationId}
              onDownload={handleDownloadVoid}
              onError={markBroken}
            />
          ))}
        </div>
      )}
      {files.map((art) => {
        const Icon = getFileIcon(art.mimeType, art.filename)
        const busy = busyId === art.artifactId
        return (
          <button
            key={art.artifactId}
            type="button"
            onClick={() => void handleDownload(art)}
            disabled={busy}
            className="group flex w-full items-center gap-2.5 rounded-lg border border-border bg-background/60 px-3 py-2 text-left transition-colors hover:border-primary/40 hover:bg-primary/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 disabled:opacity-60"
          >
            <Icon className="h-4 w-4 shrink-0 text-primary/70" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-foreground">
                {art.filename}
              </span>
              {failedId === art.artifactId ? (
                <span className="block text-[10px] text-destructive">Download failed — try again</span>
              ) : art.size > 0 ? (
                <span className="block text-[10px] text-muted-foreground">{formatFileSize(art.size)}</span>
              ) : null}
            </span>
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" />
            ) : (
              <Download className="h-3.5 w-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-primary" />
            )}
          </button>
        )
      })}
    </div>
  )
}

function MessageBubbleImpl({ message, isStreaming, conversationId }: MessageBubbleProps) {
  const [copied, setCopied] = useState(false)
  const isUser = message.role === 'user'
  // Track the "copied" reset timer so we can cancel it on unmount.
  // Without this, clearing a long-running chat (clearSession,
  // navigation away) within 2 s of a Copy click would call setCopied
  // on an unmounted component — a benign console warning today,
  // a future bug source as React's strict semantics tighten (N6).
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => {
    if (copyTimerRef.current !== null) clearTimeout(copyTimerRef.current)
  }, [])

  const handleCopy = useCallback(() => {
    // ``navigator.clipboard.writeText`` returns a promise that rejects
    // on non-secure contexts (some self-hosted setups on plain http://
    // with non-localhost hostnames) or denied permissions.  Surface
    // the failure rather than silently swallowing it.
    void navigator.clipboard.writeText(message.content).catch((err) => {
      console.warn('[chat] copy to clipboard failed', err)
    })
    setCopied(true)
    if (copyTimerRef.current !== null) clearTimeout(copyTimerRef.current)
    copyTimerRef.current = setTimeout(() => {
      copyTimerRef.current = null
      setCopied(false)
    }, 2000)
  }, [message.content])

  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="flex items-start gap-2 max-w-[80%]">
          <div className="rounded-2xl rounded-tr-sm bg-primary px-4 py-2.5 text-sm text-primary-foreground">
            <div className="whitespace-pre-wrap break-words">{message.content}</div>
            {message.attachments && message.attachments.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2">
                {message.attachments.map((a, i) =>
                  isImageAttachment(a) ? (
                    <img
                      key={i}
                      src={`data:${a.mimeType};base64,${a.data}`}
                      className="max-h-48 min-h-12 min-w-12 rounded-lg border border-primary-foreground/20 object-cover"
                      alt={a.name}
                    />
                  ) : (
                    <div key={i} className="flex items-center gap-1.5 rounded-lg bg-primary-foreground/15 px-2.5 py-1 text-xs text-primary-foreground">
                      {(() => { const Icon = getFileIcon(a.mimeType, a.name); return <Icon className="h-3.5 w-3.5 shrink-0 opacity-70" /> })()}
                      <span className="truncate max-w-[150px]">{a.name}</span>
                      <span className="opacity-70">{formatFileSize(a.size)}</span>
                    </div>
                  ),
                )}
              </div>
            )}
          </div>
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/10">
            <User className="h-4 w-4 text-primary" />
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="flex justify-start">
      <div className="flex items-start gap-2 min-w-0 flex-1">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/10">
          {isStreaming ? (
            <Loader2 className="h-4 w-4 animate-spin text-primary" />
          ) : (
            <BrainCircuit className="h-4 w-4 text-primary" />
          )}
        </div>
        <div className={cn('rounded-2xl rounded-tl-sm border bg-card px-4 py-3 min-w-0 overflow-hidden')}>
          {/* What the model said while working, then its tool calls, then the answer. */}
          <WorkingNotes notes={message.activity} />
          {message.toolCalls && message.toolCalls.length > 0 && (
            <ToolCallsSummary calls={message.toolCalls} />
          )}

          {/* Content */}
          {message.content && (
            <Markdown content={message.content} relaxed disableMermaid={isStreaming} />
          )}

          {/* Streaming cursor */}
          {isStreaming && !message.content && (
            <span className="inline-block h-4 w-1.5 animate-pulse bg-primary/60 align-text-bottom" />
          )}

          {/* Agent-produced downloadable files */}
          {!isStreaming && conversationId && message.artifacts && message.artifacts.length > 0 && (
            <ArtifactDownloads artifacts={message.artifacts} conversationId={conversationId} />
          )}

          {/* Copy button — only for finalized messages with content */}
          {!isStreaming && message.content && (
            <div className="mt-2 flex items-center gap-2">
              <button
                onClick={handleCopy}
                className="flex items-center gap-1 text-[10px] text-muted-foreground transition-colors hover:text-foreground"
              >
                {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                {copied ? 'Copied' : 'Copy'}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

/**
 * Memoized: the chat re-renders on every streaming token (the live
 * `streamingText` changes), and without memo EVERY prior message would
 * re-render and RE-PARSE its Markdown (incl. mermaid/katex) on each token —
 * O(messages × tokens) work on the main thread that froze the tab on long
 * conversations. `message` objects are stable references while a turn streams
 * (the store isn't touched until turn_complete), so shallow-prop memo skips
 * every settled bubble and only the live StreamingBubble re-renders.
 */
export const MessageBubble = memo(MessageBubbleImpl)
