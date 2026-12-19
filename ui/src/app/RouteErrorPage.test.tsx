import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { RouteErrorPage, NotFoundPage } from './RouteErrorPage'

/**
 * A React error boundary cannot see a React Router error: the router catches it
 * and renders `errorElement`, at which point the boundary's own state is clean,
 * so it renders its children. That is how every route error — a 404, a failed
 * loader, a stale lazy chunk — used to render as a blank page. These tests pin
 * the replacement: every route error says what happened and what to do next.
 */

function Thrower({ error }: { error: unknown }): never {
  throw error
}

function renderWithError(error: unknown) {
  const router = createMemoryRouter(
    [{ path: '/', element: <Thrower error={error} />, errorElement: <RouteErrorPage /> }],
    { initialEntries: ['/'] },
  )
  return render(<RouterProvider router={router} />)
}

function renderUnmatchedRoute() {
  // No route matches, and there is no catch-all: the router raises a 404
  // ErrorResponse, which is what reaches `errorElement` in the real app.
  const router = createMemoryRouter(
    [{ path: '/', element: <div>home</div>, errorElement: <RouteErrorPage /> }],
    { initialEntries: ['/does-not-exist'] },
  )
  return render(<RouterProvider router={router} />)
}

const RUNNING_ENTRY = '/assets/index-running123.js'

function indexWithEntry(src: string) {
  return `<script type="module" src="${src}"></script>`
}

function serveBuild(index: Response | Error) {
  document.head.insertAdjacentHTML('beforeend', indexWithEntry(RUNNING_ENTRY))
  const fetchIndex = vi.fn()
  if (index instanceof Error) fetchIndex.mockRejectedValue(index)
  else fetchIndex.mockResolvedValue(index)
  vi.stubGlobal('fetch', fetchIndex)
  return fetchIndex
}

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  document.head.querySelector(`script[src="${RUNNING_ENTRY}"]`)?.remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('RouteErrorPage', () => {
  it('renders a not-found state for an unmatched URL', () => {
    renderUnmatchedRoute()
    expect(screen.getByText('Page not found')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/')
  })

  it('reports an update when the deployed entry point differs from the running entry point', async () => {
    const fetchIndex = serveBuild(new Response(indexWithEntry('/assets/index-current456.js')))
    renderWithError(new TypeError('Failed to fetch dynamically imported module: /assets/x.js'))
    expect(await screen.findByText('A new version is available')).toBeInTheDocument()
    expect(fetchIndex).toHaveBeenCalledWith('/index.html', expect.objectContaining({ cache: 'no-store' }))
    expect(screen.getByRole('button', { name: /reload/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/')
  })

  it.each([
    () => new Response(indexWithEntry(RUNNING_ENTRY)),
    () => new Response(indexWithEntry('/assets/index-current456.js'), { status: 503 }),
    () => new Response('<title>Sign in</title>'),
    () => new Error('offline'),
  ])('offers recovery when the index cannot confirm an update (%#)', async (index) => {
    const fetchIndex = serveBuild(index())
    await act(async () => { renderWithError(new TypeError('Failed to fetch dynamically imported module: /assets/x.js')) })
    expect(fetchIndex).toHaveBeenCalledOnce()
    expect(screen.getByText('Page couldn’t load')).toBeInTheDocument()
    expect(screen.queryByText('A new version is available')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/')
  })

  it.each([
    'error loading dynamically imported module',   // Firefox
    'Importing a module script failed',            // Safari
    'Failed to fetch dynamically imported module', // Chrome
  ])('recognises the chunk-load failure wording of every browser: %s', (message) => {
    renderWithError(new TypeError(message))
    expect(screen.getByText('Page couldn’t load')).toBeInTheDocument()
  })

  it('reloads the page when the recovery action is used', () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    renderWithError(new TypeError('Failed to fetch dynamically imported module'))
    screen.getByRole('button', { name: /reload/i }).click()
    expect(reload).toHaveBeenCalledOnce()
  })

  it('shows the message of an unexpected error rather than swallowing it', () => {
    renderWithError(new Error('loader exploded'))
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(screen.getByText('loader exploded')).toBeInTheDocument()
  })

  it('offers a way out of an unexpected error', () => {
    renderWithError(new Error('loader exploded'))
    expect(screen.getByRole('button', { name: /reload/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/')
  })

  it('logs the cause before degrading to a generic screen', () => {
    const error = new Error('loader exploded')
    renderWithError(error)
    expect(console.error).toHaveBeenCalledWith('Route error:', error)
  })

  it('never renders an empty page for an unknown error shape', () => {
    renderWithError('a bare string')
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
  })
})

describe('NotFoundPage', () => {
  it('renders the not-found state without a route error', () => {
    const router = createMemoryRouter([{ path: '*', element: <NotFoundPage /> }], {
      initialEntries: ['/projects'],
    })
    render(<RouterProvider router={router} />)
    expect(screen.getByText('Page not found')).toBeInTheDocument()
  })
})
