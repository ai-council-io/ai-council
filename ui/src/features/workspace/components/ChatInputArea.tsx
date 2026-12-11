import {
  useCallback,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
} from 'react'
import { Paperclip, Send, Square, X } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { isImageFileUrlPaste, isClipboardFileReadable, CLIPBOARD_IMAGE_HINT } from '@/lib/clipboard'
import { taskDraftKey, useDraft } from '@/stores/draft-store'
import {
  useAttachmentUpload,
  type UploadedAttachment,
} from '../api/use-attachment-upload'
import type { SendResult } from '@/lib/send-result'
import { extractApiError } from '@/lib/api-errors'


// --------------------------------------------------------------------------- #
// ChatInputArea — workspace TaskDetailPage left-pane bottom slot (T6.9, P6,  #
// ADR-025; attachments + drag-drop landed in T6.10.h). Hosts the user's      #
// compose textarea + Send button + Stop control + per-turn attachment chips. #
//                                                                             #
// Drag-drop semantics:                                                        #
//   * Dragging files anywhere over the input body lights a dashed overlay.   #
//   * Dropping triggers parallel multipart uploads via                        #
//     ``useAttachmentUpload``.  Each file is staged as a chip carrying       #
//     three states — uploading / ready / error.                              #
//   * Paperclip button opens the native file picker as a fallback.           #
//                                                                             #
// Sends behaviour (T6.10.h):                                                  #
//   * Empty draft + zero attachments → Send disabled.                        #
//   * Any non-empty draft AND every staged chip in 'ready' state → enabled.  #
//   * On send, the caller receives the prompt text plus ``ready`` attachment #
//     paths.  Chips with errors are dropped silently — caller never sees     #
//     them.  Successful chips clear after the send fires.                    #
// --------------------------------------------------------------------------- #


export interface ChatInputAreaProps {
  /** Per-task identifier — required to forward uploads to the right
   *  ``/api/v1/tasks/{taskId}/attachments`` endpoint.  Empty string
   *  disables uploads (component still renders the rest of the UI). */
  taskId?: string
  /** Submit the composed message. MUST report whether the server took it:
   *  the draft is dropped only on `{ ok: true }`. A caller that returns
   *  nothing keeps the old fire-and-forget contract (tests, storybook), but
   *  the real caller reports — clearing the box on an unconfirmed send is
   *  what destroyed a user's message with nothing to recover it from. */
  onSendMessage?: (
    message: string, attachmentPaths: string[],
  ) => Promise<SendResult> | void
  onStop?: () => void
  /** Drives Stop visibility, the streaming-tinted header, and the
   *  send-disabled state. Caller flips on at turn start, off on
   *  turn_complete. */
  isStreaming?: boolean
  /** The header while a turn runs: who is working, read off the turn's own
   *  rows (`deriveTurnActivity`) — the mentor or the agent. */
  workingLabel?: string
  /** Soft-disable for cases like "bridge not connected yet". Greys out
   *  textarea + Send and shows a dedicated placeholder. */
  disabled?: boolean
}


const MAX_TEXTAREA_HEIGHT_PX = 5 * 22  // ~5 lines @ leading-[1.4]
// Match the api-gateway edge cap (25 MiB) so the UI surfaces the
// rejection before it crosses the trust boundary.
const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


type ChipState = 'uploading' | 'ready' | 'error'


interface AttachmentChip {
  /** Stable id — survives across renders so the chip strip's keys
   *  stay aligned. */
  id: string
  state: ChipState
  filename: string
  /** Size in bytes for the caption.  ``-1`` until upload completes. */
  size: number
  /** Populated on success — the absolute on-disk path the runner will
   *  see.  Empty until ``state === 'ready'``. */
  path: string
  /** Populated on failure.  Surfaces in the chip's tooltip + caption. */
  errorMessage: string
}


function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? '' : 's'}`
}


type StatusTone = 'streaming' | 'ready' | 'attached' | 'uploading' | 'error'

/** The composer's header line — one source of truth for its text and tone. */
function composerStatus(s: {
  isSending: boolean
  isStreaming: boolean
  workingLabel: string
  uploadingCount: number
  errorCount: number
  readyCount: number
}): { label: string; tone: StatusTone } {
  if (s.isSending) return { label: 'Sending…', tone: 'uploading' }
  if (s.isStreaming) return { label: s.workingLabel, tone: 'streaming' }
  if (s.uploadingCount > 0) {
    return { label: `Uploading ${plural(s.uploadingCount, 'file')}`, tone: 'uploading' }
  }
  if (s.errorCount > 0) return { label: `${plural(s.errorCount, 'attachment')} failed`, tone: 'error' }
  if (s.readyCount > 0) return { label: `${plural(s.readyCount, 'file')} attached`, tone: 'attached' }
  return { label: 'Ready', tone: 'ready' }
}


function _formatSize(bytes: number): string {
  if (bytes < 0) return ''
  if (bytes < 1024) return `${bytes} b`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kb`
  return `${(bytes / (1024 * 1024)).toFixed(1)} mb`
}


export function ChatInputArea({
  taskId = '',
  onSendMessage,
  onStop,
  isStreaming = false,
  workingLabel = 'Agent is working',
  disabled = false,
}: ChatInputAreaProps) {
  // Draft + staged chips are scoped to the task: TaskDetailPage stays mounted
  // when the task id changes, so component-local state would carry a
  // half-written message (and its uploads) into every task the user opens.
  const {
    text: draft,
    attachments: chips,
    setText: setDraft,
    setAttachments: setChips,
  } = useDraft<AttachmentChip>(taskDraftKey(taskId))
  const [isDragOver, setIsDragOver] = useState(false)
  // A submit in flight. The composer holds the text until the server confirms,
  // so it must also refuse a second Enter in the meantime — two un-acked
  // messages at once are also what makes the ack FIFO bind to the wrong one.
  const [isSending, setIsSending] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const dragCounterRef = useRef(0)
  const { upload } = useAttachmentUpload()

  const trimmed = draft.trim()
  const uploadingCount = chips.filter((c) => c.state === 'uploading').length
  const readyChips = chips.filter((c) => c.state === 'ready')
  const errorCount = chips.filter((c) => c.state === 'error').length
  const hasReadyChips = readyChips.length > 0
  // Send is allowed WHILE a turn streams, and it is not type-ahead: the message
  // goes INTO the running turn (orchestrator dispatches an `interject`), so the
  // worker reads it inside the work being watched rather than after it. Only
  // when there is no live turn left to reach does it fall back to a new turn.
  // Only a hard `disabled` (e.g. bridge not connected) or in-flight uploads block.
  const canSend =
    (trimmed.length > 0 || hasReadyChips) &&
    !disabled &&
    !isSending &&
    uploadingCount === 0

  // These close over the CURRENT task's chip setter, so an upload that resolves
  // after the user switched tasks still lands on the task it was started from.
  const updateChip = useCallback(
    (id: string, patch: Partial<AttachmentChip>) => {
      setChips((prev) =>
        prev.map((c) => (c.id === id ? { ...c, ...patch } : c)),
      )
    },
    [setChips],
  )

  const removeChip = useCallback((id: string) => {
    setChips((prev) => prev.filter((c) => c.id !== id))
  }, [setChips])

  const startUpload = useCallback(
    async (file: File) => {
      if (!taskId) {
        return
      }
      const id = `${Date.now()}-${file.name}-${Math.random().toString(36).slice(2, 8)}`

      // Pre-flight client-side size cap — skip the network round-trip
      // when the file is over the api-gateway edge limit.
      if (file.size > MAX_ATTACHMENT_BYTES) {
        setChips((prev) => [
          ...prev,
          {
            id,
            state: 'error',
            filename: file.name,
            size: file.size,
            path: '',
            errorMessage: `file exceeds ${MAX_ATTACHMENT_BYTES} byte limit`,
          },
        ])
        return
      }

      setChips((prev) => [
        ...prev,
        {
          id,
          state: 'uploading',
          filename: file.name,
          size: -1,
          path: '',
          errorMessage: '',
        },
      ])

      try {
        const result: UploadedAttachment = await upload(taskId, file)
        updateChip(id, {
          state: 'ready',
          filename: result.originalFilename || file.name,
          size: result.sizeBytes,
          path: result.path,
        })
      } catch (err) {
        const message =
          extractApiError(err, 'upload failed')
        updateChip(id, {
          state: 'error',
          errorMessage: message,
        })
      }
    },
    [taskId, upload, updateChip, setChips],
  )

  const handleFiles = useCallback(
    (files: FileList | null) => {
      if (files === null) return
      // Indexed access rather than ``.item(i)`` — jsdom's FileList
      // polyfill (and some older browsers) don't provide ``.item``.
      for (let i = 0; i < files.length; i++) {
        const file = files[i]
        if (file !== undefined) {
          void startUpload(file)
        }
      }
    },
    [startUpload],
  )

  const handlePaperclipClick = useCallback(() => {
    fileInputRef.current?.click()
  }, [])

  const handleFileInputChange = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      handleFiles(e.target.files)
      // Reset the input so re-selecting the same file fires onChange again.
      e.target.value = ''
    },
    [handleFiles],
  )

  // Pasted clipboard images need a readability probe before upload: Safari
  // exposes Telegram images as a valid-looking File whose bytes are unreadable
  // (sandboxed source → NotReadableError), which would otherwise fail the
  // multipart upload with a cryptic error. Readable ones upload; unreadable
  // ones get the drag-drop / attach hint instead.
  const handlePastedImages = useCallback(
    async (files: File[]) => {
      let anyUnreadable = false
      for (const f of files) {
        if (await isClipboardFileReadable(f)) void startUpload(f)
        else anyUnreadable = true
      }
      if (anyUnreadable) toast.info(CLIPBOARD_IMAGE_HINT)
    },
    [startUpload],
  )

  const handlePaste = useCallback(
    (e: ClipboardEvent<HTMLTextAreaElement>) => {
      const items = e.clipboardData?.items
      if (!items) return
      // Indexed loop, not for-of — jsdom's DataTransferItemList polyfill
      // mirrors the FileList gap noted above and has no iterator.
      const imageFiles: File[] = []
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        if (item && item.type.startsWith('image/')) {
          const file = item.getAsFile()
          if (file !== null) imageFiles.push(file)
        }
      }
      if (imageFiles.length > 0) {
        e.preventDefault()
        void handlePastedImages(imageFiles)
        return
      }

      // Some apps expose an image only as a bare file:// link (no File at all);
      // that is unreadable too — surface the hint; other text pastes fall through.
      if (isImageFileUrlPaste(e.clipboardData)) {
        e.preventDefault()
        toast.info(CLIPBOARD_IMAGE_HINT)
      }
    },
    [handlePastedImages],
  )

  const submit = useCallback(async () => {
    if (!canSend) return
    const paths = readyChips.map((c) => c.path)
    setIsSending(true)
    try {
      const result = await onSendMessage?.(trimmed, paths)
      // A caller that reports nothing keeps the old contract. A caller that
      // reports a refusal keeps the user's text exactly where they left it —
      // there is no other copy of it anywhere in the system.
      if (result && !result.ok) return
      setDraft('')
      // Drop ready chips on success; keep error chips so the user sees
      // what failed and can dismiss explicitly.
      setChips((prev) => prev.filter((c) => c.state === 'error'))
      if (textareaRef.current) {
        textareaRef.current.style.height = 'auto'
      }
    } finally {
      setIsSending(false)
      // The textarea was disabled for the round trip, which drops focus —
      // give it back so the next message can be typed straight away.
      textareaRef.current?.focus()
    }
  }, [canSend, readyChips, trimmed, onSendMessage, setDraft, setChips])

  const handleSend = useCallback(() => { void submit() }, [submit])

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault()
        handleSend()
      }
    },
    [handleSend],
  )

  const handleInput = useCallback(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, MAX_TEXTAREA_HEIGHT_PX) + 'px'
  }, [])

  // Drag-drop handlers — counter pattern needed because dragenter +
  // dragleave fire on every child element transition, not just on the
  // wrapper boundary.
  const handleDragEnter = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!taskId || disabled) return
      // Only react to file drags; ignore in-page text/element drags.
      if (!e.dataTransfer.types.includes('Files')) return
      e.preventDefault()
      dragCounterRef.current += 1
      setIsDragOver(true)
    },
    [taskId, disabled],
  )

  const handleDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) {
      setIsDragOver(false)
    }
  }, [])

  const handleDragOver = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!taskId || disabled) return
      if (!e.dataTransfer.types.includes('Files')) return
      e.preventDefault()
      e.dataTransfer.dropEffect = 'copy'
    },
    [taskId, disabled],
  )

  const handleDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      e.preventDefault()
      dragCounterRef.current = 0
      setIsDragOver(false)
      if (!taskId || disabled) return
      handleFiles(e.dataTransfer.files)
    },
    [taskId, disabled, handleFiles],
  )

  // Every placeholder fits one line on a phone: a wrapped one scrolls inside the
  // one-row field. Why the chat is off is said elsewhere on the page (the task's
  // status, the chat's notice banner); the Enter hint lives on the field's title.
  let placeholder: string
  if (disabled) {
    placeholder = 'Chat is unavailable'
  } else if (isSending) {
    placeholder = 'Sending…'
  } else if (isStreaming) {
    placeholder = 'Say it now, mid-turn…'
  } else {
    placeholder = 'Message the agent…'
  }

  const sendLabel = isSending ? 'Sending…' : isStreaming ? 'Interject' : 'Send'

  const { label: statusLabel, tone: statusTone } = composerStatus({
    isSending, isStreaming, workingLabel, uploadingCount, errorCount,
    readyCount: readyChips.length,
  })

  return (
    <div
      data-testid="chat-input-area"
      onDragEnter={handleDragEnter}
      onDragLeave={handleDragLeave}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
      className={cn(
        'relative shrink-0 border-t bg-background',
        // Subtle amber wash mirrors the streaming pulse dot in
        // ChatStream's header — single visual vocabulary for "live".
        isStreaming && 'border-t-amber-500/40 bg-amber-500/[0.02]',
      )}
    >
      {/* Drag-drop overlay — covers the whole component while a file
          drag is hovering. */}
      {isDragOver && (
        <div
          data-testid="chat-input-drop-overlay"
          className="pointer-events-none absolute inset-1 z-10 flex items-center justify-center rounded-lg border-2 border-dashed border-primary/40 bg-background/90"
        >
          <span className="text-sm font-medium text-foreground/80">
            Drop to attach to this message
          </span>
        </div>
      )}

      {/* Top strip — what the composer is doing on the left, Stop on the right. */}
      <header className="flex min-h-9 items-center justify-between gap-2 px-4 pt-2">
        <div className="flex min-w-0 items-center gap-2">
          <span
            data-testid="chat-input-status"
            className={cn(
              'truncate text-xs',
              statusTone === 'streaming' &&
                'font-medium text-amber-700 dark:text-amber-400',
              statusTone === 'ready' && 'text-muted-foreground',
              statusTone === 'attached' &&
                'text-emerald-700 dark:text-emerald-400',
              statusTone === 'uploading' &&
                'text-foreground/80',
              statusTone === 'error' && 'text-destructive',
            )}
          >
            {statusLabel}
          </span>
        </div>

        {/* Stop — top-right, only while a turn is in flight. */}
        {isStreaming ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="chat-input-stop"
            onClick={onStop}
            className="h-7 shrink-0 border-destructive/60 px-2.5 text-destructive hover:bg-destructive/10 hover:text-destructive"
          >
            <Square className="h-3 w-3" fill="currentColor" />
            Stop
          </Button>
        ) : null}
      </header>

      {/* Attachment chip strip — visible only when there are chips.
          Single horizontal row; chips wrap so a long list grows
          downward gracefully without forcing horizontal scroll. */}
      {chips.length > 0 && (
        <div
          data-testid="chat-input-chips"
          className="flex flex-wrap items-center gap-1.5 px-4 pt-2"
        >
          {chips.map((chip) => (
            <ChipView key={chip.id} chip={chip} onRemove={removeChip} />
          ))}
        </div>
      )}

      {/* Body — paperclip + textarea + Send. */}
      <div className="flex items-end gap-2 px-4 pb-3 pt-2">
        <Button
          type="button"
          variant="outline"
          size="icon"
          data-testid="chat-input-attach"
          onClick={handlePaperclipClick}
          disabled={!taskId || disabled || isStreaming}
          title={
            !taskId
              ? 'Attachments are not available here'
              : 'Attach a file (or drop it onto the chat)'
          }
          className="shrink-0"
        >
          <Paperclip />
          <span className="sr-only">Attach file</span>
        </Button>
        <input
          ref={fileInputRef}
          type="file"
          multiple
          onChange={handleFileInputChange}
          className="hidden"
          data-testid="chat-input-file-input"
        />
        <textarea
          ref={textareaRef}
          data-testid="chat-input-textarea"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          onInput={handleInput}
          onPaste={handlePaste}
          rows={1}
          disabled={disabled || isSending}
          placeholder={placeholder}
          aria-label="Message to the agent"
          title="Enter sends · Shift+Enter starts a new line"
          className={cn(
            'min-h-9 min-w-0 flex-1 resize-none rounded-md border border-input bg-background px-3 py-1.5',
            // 16px on a phone: iOS zooms the page into any field typed below it.
            'text-base leading-normal sm:text-sm',
            'placeholder:text-muted-foreground',
            'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
            'disabled:cursor-not-allowed disabled:opacity-50',
          )}
        />
        <Button
          type="button"
          data-testid="chat-input-send"
          onClick={handleSend}
          disabled={!canSend}
          aria-label={sendLabel}
          className="shrink-0"
        >
          <Send className={cn(isSending && 'animate-pulse')} />
          {/* A phone keeps the icon only; the name stays on aria-label. */}
          <span className="hidden sm:inline">{sendLabel}</span>
        </Button>
      </div>
    </div>
  )
}


interface ChipViewProps {
  chip: AttachmentChip
  onRemove: (id: string) => void
}


function ChipView({ chip, onRemove }: ChipViewProps) {
  const dotTone =
    chip.state === 'uploading'
      ? 'bg-muted-foreground/50 animate-pulse'
      : chip.state === 'ready'
        ? 'bg-emerald-500'
        : 'bg-destructive'

  const caption =
    chip.state === 'uploading'
      ? 'Uploading…'
      : chip.state === 'ready'
        ? _formatSize(chip.size)
        : chip.errorMessage || 'Upload failed'

  return (
    <div
      data-testid="chat-input-chip"
      data-chip-state={chip.state}
      title={
        chip.state === 'error'
          ? `${chip.filename} — ${chip.errorMessage || 'Upload failed'}`
          : chip.filename
      }
      className={cn(
        'inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md border bg-background px-2 py-0.5 text-xs sm:max-w-[260px]',
        chip.state === 'error'
          ? 'border-destructive/60'
          : chip.state === 'ready'
            ? 'border-emerald-700/40 dark:border-emerald-400/40'
            : 'border-border/60',
      )}
    >
      <span
        aria-hidden
        className={cn('h-1.5 w-1.5 shrink-0 rounded-full', dotTone)}
      />
      <span
        className={cn(
          'min-w-0 truncate font-mono',
          chip.state === 'error' ? 'text-destructive' : 'text-foreground/80',
        )}
      >
        {chip.filename}
      </span>
      <span
        className={cn(
          'shrink-0 text-[11px]',
          chip.state === 'error'
            ? 'text-destructive/80'
            : 'text-muted-foreground',
        )}
      >
        {caption}
      </span>
      <button
        type="button"
        data-testid="chat-input-chip-remove"
        onClick={() => onRemove(chip.id)}
        aria-label={`Remove attachment ${chip.filename}`}
        className={cn(
          'ml-0.5 inline-flex items-center justify-center h-3.5 w-3.5 shrink-0',
          'text-muted-foreground/60 hover:text-foreground transition-colors',
        )}
      >
        <X className="h-3 w-3" />
      </button>
    </div>
  )
}


export default ChatInputArea
