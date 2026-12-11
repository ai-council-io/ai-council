import { useState } from 'react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Check, Copy, Link2, Loader2, Mail, OctagonX, Snowflake } from 'lucide-react'
import { toast } from 'sonner'
import { useShareByEmail, useShareByLink } from '../api/use-conversations'

interface ShareDialogProps {
  conversationId: string | null
  conversationTitle: string
  open: boolean
  onOpenChange: (open: boolean) => void
  /**
   * True when the assistant is mid-stream for this conversation. The
   * link-share fork would race the bridge's end-of-turn batch persist and
   * produce a truncated snapshot, so we both disable the button and let the
   * server confirm with a 409 if the user gets the click in anyway.
   */
  isStreaming?: boolean
}

export function ShareDialog({
  conversationId,
  conversationTitle,
  open,
  onOpenChange,
  isStreaming = false,
}: ShareDialogProps) {
  const [email, setEmail] = useState('')
  const [linkUrl, setLinkUrl] = useState('')
  const [linkError, setLinkError] = useState('')
  const [copied, setCopied] = useState(false)

  const shareEmail = useShareByEmail()
  const shareLink = useShareByLink()

  // Reset transient state whenever the dialog (re)opens for a conversation.
  // Adjusting state during render on a prop change is React's recommended
  // alternative to a reset effect (avoids a cascading-render lint error).
  const resetKey = open ? (conversationId ?? '') : ''
  const [prevResetKey, setPrevResetKey] = useState(resetKey)
  if (resetKey !== prevResetKey) {
    setPrevResetKey(resetKey)
    setEmail('')
    setLinkUrl('')
    setLinkError('')
    setCopied(false)
  }

  const handleEmailShare = () => {
    const target = email.trim()
    if (!conversationId || !target) return
    shareEmail.mutate(
      { id: conversationId, email: target },
      {
        onSuccess: () => {
          toast.success(`Sent a copy to ${target}`)
          setEmail('')
          onOpenChange(false)
        },
        onError: (err: unknown) => {
          const detail =
            (err as { response?: { data?: { detail?: string } } })?.response?.data
              ?.detail ?? 'Could not share with that user'
          toast.error(detail)
        },
      },
    )
  }

  const handleGenerateLink = () => {
    if (!conversationId) return
    setLinkError('')
    shareLink.mutate(conversationId, {
      onSuccess: (res) => {
        setLinkUrl(`${window.location.origin}${res.url}`)
        setLinkError('')
        setCopied(false)
      },
      onError: (err: unknown) => {
        // 409 = the assistant is still mid-turn (claude-bridge hasn't flushed
        // yet). Surface the server's user-facing message INLINE in the dialog
        // — where the user is looking — rather than a bottom-right toast that
        // collides with / hides behind the chat-input bar.
        const resp = (err as { response?: { status?: number; data?: { detail?: string } } })
          ?.response
        setLinkError(
          resp?.status === 409 && resp.data?.detail
            ? resp.data.detail
            : 'Could not generate a share link. Please try again.',
        )
      },
    })
  }

  const handleCopy = () => {
    if (!linkUrl) return
    void navigator.clipboard.writeText(linkUrl).then(
      () => {
        setCopied(true)
        toast.success('Link copied')
        setTimeout(() => setCopied(false), 2000)
      },
      () => toast.error('Copy failed — select and copy manually'),
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* min-w-0: DialogContent is a CSS grid; its implicit ``min-width: auto``
          (= min-content) otherwise OVERRIDES max-w-md when a child can't shrink,
          so a long title used to blow the modal out to full width. */}
      <DialogContent className="min-w-0 sm:max-w-md">
        <DialogHeader className="min-w-0">
          <DialogTitle>Share conversation</DialogTitle>
          {/* line-clamp (wrap to 2 lines) + break-words, NOT truncate (nowrap):
              wrapping text's min-content is the longest word, so the modal keeps
              its width even for a long conversation title. */}
          <DialogDescription className="line-clamp-2 break-words">
            “{conversationTitle || 'Untitled chat'}”
          </DialogDescription>
        </DialogHeader>

        <Tabs defaultValue="email" className="mt-1">
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="email" className="gap-1.5">
              <Mail className="h-3.5 w-3.5" /> By email
            </TabsTrigger>
            <TabsTrigger value="link" className="gap-1.5">
              <Link2 className="h-3.5 w-3.5" /> By link
            </TabsTrigger>
          </TabsList>

          {/* --- Email: push an editable copy into a user's history --- */}
          <TabsContent value="email" className="space-y-3 pt-3">
            <p className="text-sm text-muted-foreground">
              Send a registered user their own editable copy. They can continue
              it and re-share — your conversation stays separate.
            </p>
            <div className="flex items-center gap-2">
              <Input
                type="email"
                placeholder="teammate@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleEmailShare()
                }}
                autoFocus
              />
              <Button
                onClick={handleEmailShare}
                disabled={!email.trim() || shareEmail.isPending}
              >
                {shareEmail.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  'Share'
                )}
              </Button>
            </div>
          </TabsContent>

          {/* --- Link: a frozen, read-only public snapshot --- */}
          <TabsContent value="link" className="space-y-3 pt-3">
            <div className="flex items-start gap-2 rounded-lg border border-border/60 bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
              <Snowflake className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-500" />
              <span>
                A link captures a <strong>frozen snapshot</strong> of this
                moment — later messages won&rsquo;t appear. Anyone with the link
                can read it; signed-in users can import their own editable copy.
              </span>
            </div>

            {linkError && !linkUrl && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
              >
                <OctagonX className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>{linkError}</span>
              </div>
            )}

            {linkUrl ? (
              <div className="flex items-center gap-2">
                <Input readOnly value={linkUrl} className="font-mono text-xs" />
                <Button variant="outline" size="icon" onClick={handleCopy}>
                  {copied ? (
                    <Check className="h-4 w-4 text-emerald-500" />
                  ) : (
                    <Copy className="h-4 w-4" />
                  )}
                </Button>
              </div>
            ) : (
              <>
                {isStreaming && (
                  <p className="text-xs text-muted-foreground">
                    Wait for the AI response to finish — the snapshot would
                    be missing the in-flight reply otherwise.
                  </p>
                )}
                <Button
                  onClick={handleGenerateLink}
                  disabled={shareLink.isPending || isStreaming}
                  className="w-full"
                >
                  {shareLink.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <>
                      <Link2 className="mr-1.5 h-4 w-4" /> Generate link
                    </>
                  )}
                </Button>
              </>
            )}
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  )
}
