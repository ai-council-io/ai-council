import { useState, useRef, useCallback, type KeyboardEvent, type ClipboardEvent, type ChangeEvent, type DragEvent } from 'react'
import { Button } from '@/components/ui/button'
import { chatDraftKey, useDraft } from '@/stores/draft-store'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Send, RotateCcw, Globe, Square, Paperclip, X, Check, Upload } from 'lucide-react'
import { useUiStore, LANGUAGE_LABELS, type ResponseLanguage } from '@/stores/ui-store'
import { toast } from 'sonner'
import { isImageFileUrlPaste, isClipboardFileReadable, CLIPBOARD_IMAGE_HINT } from '@/lib/clipboard'
import type { SendResult } from '@/lib/send-result'
import type { Attachment } from '../types'
import { formatFileSize, getFileIcon, readFileAsAttachment, validateAttachment } from '../utils/attachment-utils'

// Office formats list both the extension and the MIME type because
// macOS Safari/Chrome often report File.type as application/octet-stream
// or empty for .docx, so MIME-only filtering silently hides them in the
// native NSOpenPanel picker. Extensions are honoured by every OS picker.
const FILE_ACCEPT = [
  'image/*',
  '.txt', '.md', '.py', '.ts', '.tsx', '.js', '.jsx', '.json',
  '.yaml', '.yml', '.toml', '.csv', '.pdf', '.html', '.css',
  '.sh', '.rs', '.go', '.java', '.c', '.cpp', '.h', '.sql',
  '.xml', '.ini', '.cfg', '.log',
  '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.rtf', '.odt',
  'application/msword',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  'application/vnd.ms-excel',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  'application/vnd.ms-powerpoint',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  'application/rtf',
  'application/vnd.oasis.opendocument.text',
].join(',')
// Matches `BridgeSettings.max_message_length` (default 100000).  Client-side
// cap lets us catch oversize prompts before the wire trip; the bridge
// still validates and surfaces a `message_too_long` warning if a caller
// (custom client, test, replay) bypasses this.
const MAX_MESSAGE_LENGTH = 100000

/** Over the composer while an answer runs: what sending now does, and the stop. */
function TurnStrip({ onCancel }: Readonly<{ onCancel: () => void }>) {
  return (
    <div className="mx-auto mb-2 flex max-w-3xl items-center justify-between gap-2 px-1">
      <span data-testid="chat-input-turn-hint" className="min-w-0 truncate text-xs text-muted-foreground">
        A message sent now joins this answer
      </span>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={onCancel}
        title="Stop generation"
        className="h-7 shrink-0 border-destructive/60 px-2.5 text-destructive hover:bg-destructive/10 hover:text-destructive"
      >
        <Square className="h-3 w-3" fill="currentColor" />
        Stop
      </Button>
    </div>
  )
}

interface ChatInputProps {
  /** Hand the message over and answer with the SERVER's word. The draft is
   *  cleared only on `{ok: true}`; a refusal leaves the text where it was typed
   *  and its `reason` under it (convention: text a person typed is not discarded
   *  until the server has taken it). */
  onSend: (message: string, langSuffix: string, attachments?: Attachment[]) => Promise<SendResult>
  onClear: () => void
  onCancel: () => void
  /** The conversation this draft belongs to; undefined on the "New chat" screen.
   *  The page does not remount when it changes, so the draft has to be scoped
   *  here — otherwise it follows the user into every chat they open. */
  conversationId?: string
  disabled?: boolean
  /** An answer is running: the composer stays open — what is sent joins it — and Stop is offered. */
  isStreaming?: boolean
  hasMessages?: boolean
}

export function ChatInput({ onSend, onClear, onCancel, conversationId, disabled, isStreaming, hasMessages }: Readonly<ChatInputProps>) {
  const draftKey = chatDraftKey(conversationId)
  const {
    text: value,
    attachments,
    setText: setValue,
    setAttachments,
    clear: clearDraft,
  } = useDraft<Attachment>(draftKey)
  // The send awaiting the server's word, and the last refusal — each tagged with
  // the conversation it belongs to, so neither follows the person into another.
  const [sendingKey, setSendingKey] = useState<string | null>(null)
  const [refusal, setRefusal] = useState<{ key: string; reason: string } | null>(null)
  const sending = sendingKey === draftKey
  const refusalHere = refusal?.key === draftKey ? refusal.reason : null
  const [isDragging, setIsDragging] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const responseLanguage = useUiStore((s) => s.responseLanguage)
  const setResponseLanguage = useUiStore((s) => s.setResponseLanguage)

  const addFiles = useCallback(async (files: FileList | File[]) => {
    const fileArray = Array.from(files)
    const validFiles: globalThis.File[] = []

    let current = attachments
    for (const file of fileArray) {
      const { valid, error } = validateAttachment(file, current)
      if (!valid) {
        toast.error(error)
        continue
      }
      validFiles.push(file)
      // Build a temporary placeholder so subsequent validations account for this file
      current = [...current, { type: 'file', data: '', mimeType: file.type, name: file.name, size: file.size }]
    }

    if (validFiles.length === 0) return

    const newAttachments = await Promise.all(validFiles.map(readFileAsAttachment))
    setAttachments((prev) => [...prev, ...newAttachments])
  }, [attachments, setAttachments])

  const removeAttachment = useCallback((index: number) => {
    setAttachments((prev) => prev.filter((_, i) => i !== index))
  }, [setAttachments])

  // Pasted clipboard images need a readability probe before we attach them:
  // Safari exposes Telegram images as a valid-looking File whose bytes are
  // unreadable (sandboxed source → NotReadableError). Readable ones attach;
  // unreadable ones get the drag-drop / attach hint instead of failing silently.
  const handlePastedImages = useCallback(
    async (files: File[]) => {
      const readable: File[] = []
      for (const f of files) {
        if (await isClipboardFileReadable(f)) readable.push(f)
      }
      if (readable.length > 0) await addFiles(readable)
      if (readable.length < files.length) toast.info(CLIPBOARD_IMAGE_HINT)
    },
    [addFiles],
  )

  const handlePaste = useCallback(
    (e: ClipboardEvent<HTMLTextAreaElement>) => {
      const items = e.clipboardData?.items
      if (!items) return

      // Indexed loop, NOT for-of: Safari/WebKit's DataTransferItemList is not
      // iterable (no Symbol.iterator), so `for (const item of items)` throws and
      // the whole handler aborts. (Matches the workspace ChatInputArea handler.)
      const imageFiles: File[] = []
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        if (item && item.type.startsWith('image/')) {
          const file = item.getAsFile()
          if (file) imageFiles.push(file)
        }
      }

      if (imageFiles.length > 0) {
        e.preventDefault()
        void handlePastedImages(imageFiles)
        return
      }

      // Some apps expose an image only as a bare file:// link (no File at all);
      // that is unreadable too — point the user at drag-drop / the attach button.
      if (isImageFileUrlPaste(e.clipboardData)) {
        e.preventDefault()
        toast.info(CLIPBOARD_IMAGE_HINT)
      }
    },
    [handlePastedImages],
  )

  const handleFileChange = useCallback(
    (e: ChangeEvent<HTMLInputElement>) => {
      const files = e.target.files
      if (files && files.length > 0) {
        void addFiles(files)
      }
      // Reset input so the same file can be selected again
      e.target.value = ''
    },
    [addFiles],
  )

  const handleDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDragging(true)
  }, [])

  const handleDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    // Only set false if actually leaving the container (not entering a child)
    if (e.currentTarget.contains(e.relatedTarget as Node)) return
    setIsDragging(false)
  }, [])

  const handleDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      e.preventDefault()
      setIsDragging(false)
      if (e.dataTransfer.files.length > 0) {
        void addFiles(e.dataTransfer.files)
      }
    },
    [addFiles],
  )

  const handleSend = useCallback(async () => {
    const trimmed = value.trim()
    if ((!trimmed && attachments.length === 0) || disabled || sending) return

    const langSuffix = responseLanguage !== 'auto'
      ? `\n\n[Respond in ${LANGUAGE_LABELS[responseLanguage]}]`
      : ''

    setSendingKey(draftKey)
    setRefusal(null)
    const result = await onSend(trimmed, langSuffix, attachments.length > 0 ? attachments : undefined)
    setSendingKey((current) => (current === draftKey ? null : current))
    if (!result.ok) {
      // Not taken: the text stays, and the reason reaches the screen.
      setRefusal({ key: draftKey, reason: result.reason })
      return
    }
    clearDraft()
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto'
    }
  }, [value, attachments, disabled, sending, onSend, responseLanguage, clearDraft, draftKey])

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault()
        void handleSend()
      }
    },
    [handleSend],
  )

  const handleInput = useCallback(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 5 * 24) + 'px'
  }, [])

  return (
    <div
      className="border-t bg-background p-4"
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isStreaming && <TurnStrip onCancel={onCancel} />}
      {attachments.length > 0 && (
        <div className="mx-auto max-w-3xl">
          <div className="flex flex-wrap gap-2 mx-3 mb-2">
            {attachments.map((a, i) =>
              a.type === 'image' ? (
                <div key={i} className="relative inline-block">
                  <img
                    src={`data:${a.mimeType};base64,${a.data}`}
                    className="h-20 min-w-20 rounded-lg border object-cover"
                    alt={a.name}
                  />
                  <button
                    onClick={() => removeAttachment(i)}
                    className="absolute -top-2 -right-2 rounded-full bg-destructive-surface text-destructive-surface-foreground p-0.5"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              ) : (
                <div key={i} className="relative flex items-center gap-1.5 rounded-lg border bg-muted px-3 py-1.5 text-xs">
                  {(() => { const Icon = getFileIcon(a.mimeType, a.name); return <Icon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" /> })()}
                  <span className="truncate max-w-[120px]">{a.name}</span>
                  <span className="text-muted-foreground">{formatFileSize(a.size)}</span>
                  <button
                    onClick={() => removeAttachment(i)}
                    className="ml-0.5 rounded-full bg-destructive-surface text-destructive-surface-foreground p-0.5"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              ),
            )}
          </div>
        </div>
      )}

      <div className="relative mx-auto flex max-w-3xl items-center gap-2">
        {/* A phone starts a new chat from the history its "Chats" link opens; the field gets the width. */}
        {hasMessages && (
          <Button variant="ghost" size="icon" onClick={onClear} title="New Chat" className="hidden shrink-0 md:inline-flex">
            <RotateCcw className="h-4 w-4" />
          </Button>
        )}
        <input
          ref={fileInputRef}
          type="file"
          accept={FILE_ACCEPT}
          multiple
          className="hidden"
          onChange={handleFileChange}
        />
        <Button
          variant="ghost"
          size="icon"
          onClick={() => fileInputRef.current?.click()}
          disabled={disabled || sending}
          title="Attach files"
          className="shrink-0"
        >
          <Paperclip className="h-4 w-4" />
        </Button>

        <div className="relative flex-1">
          <textarea
            ref={textareaRef}
            value={value}
            onChange={(e) => {
              setValue(e.target.value.slice(0, MAX_MESSAGE_LENGTH))
              if (refusalHere) setRefusal(null)
            }}
            onKeyDown={handleKeyDown}
            onInput={handleInput}
            onPaste={handlePaste}
            placeholder={
              disabled ? 'Connecting to Claude Code...' : isStreaming ? 'Say it now, mid-turn…' : 'Ask about architecture...'
            }
            disabled={disabled || sending}
            rows={1}
            maxLength={MAX_MESSAGE_LENGTH}
            className="w-full resize-none rounded-lg border bg-background px-3 py-3 text-sm outline-none ring-ring placeholder:text-muted-foreground focus-visible:ring-2 disabled:opacity-50 md:px-4"
          />
          {isDragging && (
            <div className="absolute inset-0 flex items-center justify-center rounded-lg border-2 border-dashed border-primary bg-primary/5">
              <div className="flex items-center gap-2 text-sm font-medium text-primary">
                <Upload className="h-4 w-4" />
                Drop files here
              </div>
            </div>
          )}
        </div>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="shrink-0"
              title={`Response language: ${LANGUAGE_LABELS[responseLanguage]}`}
            >
              <Globe className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" side="top">
            {Object.entries(LANGUAGE_LABELS).map(([code, label]) => (
              <DropdownMenuItem
                key={code}
                onClick={() => setResponseLanguage(code as ResponseLanguage)}
              >
                <span className="flex-1">{label}</span>
                {responseLanguage === code && <Check className="h-3.5 w-3.5 text-primary" />}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button
          size="icon"
          onClick={() => void handleSend()}
          disabled={disabled || sending || (!value.trim() && attachments.length === 0)}
          title={sending ? 'Sending…' : isStreaming ? 'Send now — Claude reads it at its next step' : 'Send'}
          className="shrink-0"
        >
          <Send className="h-4 w-4" />
        </Button>
      </div>
      {refusalHere && (
        <p role="alert" className="mx-auto mt-2 max-w-3xl text-xs text-destructive">
          Not sent. {refusalHere}
        </p>
      )}
    </div>
  )
}
