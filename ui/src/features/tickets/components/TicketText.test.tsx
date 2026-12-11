/**
 * A ticket's text is shown in its tracker's own format, and a format only a UI extension reads is
 * shown by that extension (ADR-230): the open UI renders markdown and shows any other text as it
 * came — escaped, without its markup.
 */
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { UiExtensionProvider, type TicketTextProps, type UiExtension } from '@/app/extension'
import { TicketText } from './TicketText'

const REDMINE_HTML = 'line one<br>line two <img src="clipboard-1.png">'

function show(provider: string, text: string, extension: UiExtension = {}) {
  return render(
    <UiExtensionProvider value={extension}>
      <TicketText
        text={text}
        provider={provider}
        projectId="p1"
        externalId="42"
        attachmentFilenames={['clipboard-1.png']}
        className="ticket-text"
      />
    </UiExtensionProvider>,
  )
}

describe('TicketText', () => {
  it('renders a markdown tracker as markdown', () => {
    const { container } = show('github', 'some **bold** words')
    expect(container.querySelector('strong')).toHaveTextContent('bold')
  })

  it('shows a format the open UI does not read as the text that came, markup and all', () => {
    const { container } = show('redmine', REDMINE_HTML)
    expect(container.querySelector('br')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('.ticket-text')).toHaveTextContent(REDMINE_HTML)
  })

  it("hands a format the extension reads to the extension's renderer", () => {
    const seen: TicketTextProps[] = []
    const extension: UiExtension = {
      ticketTextRenderers: {
        'redmine-html': (props: TicketTextProps) => {
          seen.push(props)
          return <div data-testid="extension-text">{props.text.length}</div>
        },
      },
    }
    show('redmine', REDMINE_HTML, extension)
    expect(screen.getByTestId('extension-text')).toHaveTextContent(String(REDMINE_HTML.length))
    expect(seen.at(-1)).toEqual({
      text: REDMINE_HTML,
      projectId: 'p1',
      externalId: '42',
      attachmentFilenames: ['clipboard-1.png'],
      className: 'ticket-text',
    })
  })

  it('keeps markdown its own even when an extension brings renderers', () => {
    const extension: UiExtension = {
      ticketTextRenderers: { 'redmine-html': () => <div data-testid="extension-text" /> },
    }
    const { container } = show('github', 'some **bold** words', extension)
    expect(screen.queryByTestId('extension-text')).toBeNull()
    expect(container.querySelector('strong')).toHaveTextContent('bold')
  })
})
