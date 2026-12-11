import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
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

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('RouteErrorPage', () => {
  it('renders a not-found state for an unmatched URL', () => {
    renderUnmatchedRoute()
    expect(screen.getByText('Page not found')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/')
  })

  it('treats a failed dynamic import as a new deployment, not an error', () => {
    // Vite code-splits every page. After a redeploy the old hashed chunk is gone,
    // so an open tab fails to import it. That is a stale tab, not a broken app.
    renderWithError(new TypeError('Failed to fetch dynamically imported module: /assets/x.js'))
    expect(screen.getByText('A new version is available')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /reload/i })).toBeInTheDocument()
    expect(screen.queryByText(/something went wrong/i)).not.toBeInTheDocument()
  })

  it.each([
    'error loading dynamically imported module',   // Firefox
    'Importing a module script failed',            // Safari
    'Failed to fetch dynamically imported module', // Chrome
  ])('recognises the chunk-load failure wording of every browser: %s', (message) => {
    renderWithError(new TypeError(message))
    expect(screen.getByText('A new version is available')).toBeInTheDocument()
  })

  it('reloads the page when the new-version action is used', () => {
    const reload = vi.fn()
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...window.location, reload },
    })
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
