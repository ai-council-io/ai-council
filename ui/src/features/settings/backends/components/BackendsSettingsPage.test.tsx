import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import BackendsSettingsPage from './BackendsSettingsPage'

// T7.6 page is instructions-only — no API hooks, no router state, no
// QueryClient. Renders fully with no setup. Tests assert structural
// invariants: header, three provider sections, copy-snippet behaviour,
// vendor-link safety attrs.

describe('BackendsSettingsPage', () => {
  it('renders the manifest header', () => {
    render(<BackendsSettingsPage />)
    expect(screen.getByText('AI backend access')).toBeInTheDocument()
    expect(screen.getByText('ai-backends')).toBeInTheDocument()
  })

  it('lists all three providers in order', () => {
    render(<BackendsSettingsPage />)
    expect(screen.getByText('Claude Code')).toBeInTheDocument()
    expect(screen.getByText('OpenAI Codex')).toBeInTheDocument()
    expect(screen.getByText('Google Gemini')).toBeInTheDocument()
  })

  it('shows vm-local privacy ledger strip', () => {
    render(<BackendsSettingsPage />)
    expect(screen.getByText('vm-local')).toBeInTheDocument()
    expect(screen.getByText('none through AI Council')).toBeInTheDocument()
    expect(screen.getByText('your vm only')).toBeInTheDocument()
  })

  it('renders the Claude sign-in as the user the agent runs under', () => {
    render(<BackendsSettingsPage />)
    // The recommended path — must be visible. Signed in as anyone else, the
    // credentials land in a home the agent never reads.
    expect(screen.getByText('sudo -u council-agent -H /opt/ai-council/bin/claude')).toBeInTheDocument()
  })

  it('vendor links open in new tab with secure rel attrs', () => {
    render(<BackendsSettingsPage />)
    const anthropic = screen.getByRole('link', {
      name: /console\.anthropic\.com/,
    })
    expect(anthropic).toHaveAttribute('target', '_blank')
    expect(anthropic).toHaveAttribute('rel', expect.stringContaining('noreferrer'))

    const openai = screen.getByRole('link', { name: /platform\.openai\.com/ })
    expect(openai).toHaveAttribute('target', '_blank')

    const gemini = screen.getByRole('link', { name: /aistudio\.google\.com/ })
    expect(gemini).toHaveAttribute('target', '_blank')
  })

  it('copy buttons are present for each code snippet', () => {
    render(<BackendsSettingsPage />)
    const buttons = screen.getAllByRole('button', { name: 'Copy snippet' })
    // Three providers × at least 1 snippet each — there are 6 in this
    // layout (Claude API key, Codex API key, Codex local, Gemini API key,
    // Gemini SA, plus the claude sign-in = 6).
    expect(buttons.length).toBeGreaterThanOrEqual(6)
  })

  it('copy button writes snippet to clipboard', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, { clipboard: { writeText } })

    render(<BackendsSettingsPage />)
    const buttons = screen.getAllByRole('button', { name: 'Copy snippet' })
    fireEvent.click(buttons[0])

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1)
    })
    // The first snippet on the page signs in as the user the agent runs under.
    expect(writeText).toHaveBeenCalledWith('sudo -u council-agent -H /opt/ai-council/bin/claude')
  })

  it('sends a Claude API key to the file that also reaches a task container', () => {
    // A line in config.env reaches only the processes on the VM: a task in a
    // sysbox container then ends its turn with "Not logged in" (measured 2026-11-02).
    render(<BackendsSettingsPage />)
    const text = document.body.textContent ?? ''
    expect(text).toMatch(/\/home\/council-agent\/\.claude\/settings\.json/)
    expect(text).toMatch(/"ANTHROPIC_API_KEY": "sk-ant-…"/)
    expect(text).not.toMatch(/ANTHROPIC_API_KEY=/)
  })

  it('says what a model gateway puts in the block instead of naming a guide file', () => {
    // The open build's VM guide and the offline bundle's guide are different files with
    // different sections; a file name is true for one build and sends the other's reader to
    // nothing, so the page names the variables itself.
    render(<BackendsSettingsPage />)
    const text = document.body.textContent ?? ''
    expect(text).toMatch(/model gateway/)
    expect(text).toMatch(/ANTHROPIC_BASE_URL/)
    expect(text).toMatch(/ANTHROPIC_AUTH_TOKEN/)
    expect(text).not.toMatch(/INSTALL\./)
  })

  it('offers no docker run of a worker image the release never built', () => {
    // The ai-council-worker-* images were never built by the release build nor
    // shipped in the offline bundle (ADR-221), so a snippet running one sends
    // the reader after an image that does not exist anywhere.
    render(<BackendsSettingsPage />)
    const text = document.body.textContent ?? ''
    expect(text).not.toMatch(/ai-council-worker-/)
    expect(text).not.toMatch(/docker run/)
  })

  it('tells where the agent reads a vendor key on the VM', () => {
    render(<BackendsSettingsPage />)
    expect(
      screen.getAllByText(/\/etc\/council-agent\/config\.env/).length,
    ).toBeGreaterThan(0)
  })

  it('footer renders the manifest colophon', () => {
    render(<BackendsSettingsPage />)
    expect(screen.getByText(/ai council · backends · auth/i)).toBeInTheDocument()
  })
})
