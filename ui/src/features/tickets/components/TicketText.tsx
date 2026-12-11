import { Markdown } from '@/components/common/Markdown'
import { useUiExtension, type TicketTextProps } from '@/app/extension'
import { ticketProvider } from '../api/ticket-providers'

/**
 * A ticket's text (its description or a journal note) in its tracker's own format. Markdown is
 * rendered here; a format the open UI does not read is shown by the UI extension's renderer for
 * it (ADR-230), and without one the text is shown as it came — React escapes it, so the tracker's
 * markup is visible as text and never injected as HTML.
 */
export function TicketText({ provider, ...ticket }: TicketTextProps & { provider: string }) {
  const { ticketTextRenderers } = useUiExtension()
  const format = ticketProvider(provider)?.textFormat
  if (format === 'markdown') {
    return <Markdown content={ticket.text} breaks className="text-sm text-foreground/90" />
  }
  const Renderer = format ? ticketTextRenderers?.[format] : undefined
  if (!Renderer) return <div className={ticket.className}>{ticket.text}</div>
  return <Renderer {...ticket} />
}
