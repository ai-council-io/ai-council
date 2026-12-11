import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AxiosError, type AxiosResponse } from 'axios'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { TreeLevelResponse, TreeNode, TreePathResponse } from '@/types/api'
import { TreeView } from './TreeView'

/**
 * The Code tree is read one level at a time (ADR-161). It used to arrive whole: Keycloak's was
 * 20 639 703 bytes, downloaded so that the first render could draw a few dozen rows. These tests
 * mock the one true boundary — the HTTP client — and run the hooks, the paging and the reveal for
 * real, so a component that quietly asked for the whole tree again, or stopped at the first page,
 * would fail here.
 */

vi.mock('@/lib/api-client', () => ({ apiClient: { get: vi.fn() } }))
const mockedGet = vi.mocked(apiClient.get)

const P = 'p1'
const ROOT = `${P}::directory/.`
const REPO = `${P}::directory/repo`
const SRC = `${P}::directory/repo/src`
const APP = `${P}::file/repo/src/app.py`
const CLS = `${P}::python_class/src.app.Service`
const M = (i: number) => `${P}::python_function/src.app.Service.m${i}`

const node = (
  fqn: string, name: string, node_type: string, child_count = 0, folded: TreeNode['folded'] = [],
): TreeNode => ({ fqn, name, node_type, child_count, folded })

function level(parent: string, nodes: TreeNode[], total: number, offset = 0): TreeLevelResponse {
  const end = offset + nodes.length
  return { parent_fqn: parent, nodes, total, offset, next_offset: end < total ? end : null }
}

let levels: Record<string, TreeLevelResponse | Error>
let path: TreePathResponse

function answer(url: string, params: Record<string, unknown> = {}): unknown {
  if (url === `/projects/${P}/tree/path`) return path
  if (url === `/projects/${P}/stats`) {
    return { total_nodes: 0, total_edges: 0, total_loc: 0, major_smells: 0, edges_by_type: {},
      nodes_by_type: { File: 13407, Class: 10628, Function: 74221, Directory: 3622 } }
  }
  if (url === `/projects/${P}/tree`) {
    const key = `${(params.parent as string | undefined) ?? ''}|${(params.offset as number | undefined) ?? 0}`
    const found = levels[key]
    if (found instanceof Error) throw found
    if (!found) throw new Error(`the test has no level for ${key}`)
    return found
  }
  throw new Error(`unexpected GET ${url}`)
}

function treeCalls(): string[] {
  return mockedGet.mock.calls
    .filter(([url]) => url === `/projects/${P}/tree`)
    .map(([, config]) => {
      const params = (config as { params?: Record<string, unknown> } | undefined)?.params ?? {}
      return `${(params.parent as string | undefined) ?? ''}|${(params.offset as number | undefined) ?? 0}`
    })
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { ...defaultQueryOptions, queries: { ...defaultQueryOptions.queries, retry: false } },
  })
  return (
    <MemoryRouter>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </MemoryRouter>
  )
}

function renderTree(selectedFqn: string | null = null, onSelect = vi.fn()) {
  return render(<TreeView projectId={P} selectedFqn={selectedFqn} onSelect={onSelect} />, { wrapper })
}

beforeEach(() => {
  vi.clearAllMocks()
  mockedGet.mockImplementation(async (url: string, config?: { params?: Record<string, unknown> }) =>
    ({ data: answer(url, config?.params) }) as AxiosResponse)
  levels = {
    '|0': level('', [node(ROOT, '/', 'Directory', 1)], 1),
    [`${ROOT}|0`]: level(ROOT, [node(REPO, 'repo', 'Repository', 3)], 1),
    [`${REPO}|0`]: level(REPO, [node(SRC, 'src', 'Directory', 3), node(`${P}::file/repo/README.md`, 'README.md', 'File')], 2),
    [`${SRC}|0`]: level(SRC, [node(`${P}::directory/repo/src/b_dir`, 'b_dir', 'Directory', 1), node(APP, 'app.py', 'File', 1)], 3),
    [`${SRC}|2`]: level(SRC, [node(`${P}::file/repo/src/zeta.py`, 'zeta.py', 'File')], 3, 2),
    [`${APP}|0`]: level(APP, [node(CLS, 'Service', 'Class', 3)], 1),
    [`${CLS}|0`]: level(CLS, [node(M(0), 'm0', 'Function'), node(M(1), 'm1', 'Function')], 3),
    [`${CLS}|2`]: level(CLS, [node(M(2), 'm2', 'Function')], 3, 2),
  }
  path = { fqn: '', steps: [] }
})

describe('the Code tree reads one level at a time', () => {
  it('reads the roots and the first level, and nothing else', async () => {
    renderTree()

    expect(await screen.findByText('repo')).toBeInTheDocument()
    expect(treeCalls()).toEqual(['|0', `${ROOT}|0`])
  })

  it('opens a folder when it is clicked, reading only that folder', async () => {
    renderTree()
    fireEvent.click(await screen.findByText('repo'))

    expect(await screen.findByText('src')).toBeInTheDocument()
    expect(treeCalls()).toEqual(['|0', `${ROOT}|0`, `${REPO}|0`])
  })

  it('shows how big a folder is before it is opened', async () => {
    renderTree()

    const repo = (await screen.findByText('repo')).closest('button') as HTMLElement
    expect(within(repo).getByText('3')).toBeInTheDocument()
  })

  it('says how many are left in a long folder and loads them on request', async () => {
    renderTree()
    fireEvent.click(await screen.findByText('repo'))
    fireEvent.click(await screen.findByText('src'))

    const more = await screen.findByRole('button', { name: 'Show more (1 left)' })
    expect(screen.queryByText('zeta.py')).not.toBeInTheDocument()
    fireEvent.click(more)

    expect(await screen.findByText('zeta.py')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Show more/ })).not.toBeInTheDocument()
    expect(treeCalls()).toContain(`${SRC}|2`)
  })

  it('says why a folder did not load, and loads it on retry', async () => {
    levels[`${REPO}|0`] = new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
      status: 404, statusText: 'Not Found', headers: {}, config: {} as never,
      data: { detail: 'repo is not a node of this project\'s code tree — re-open the tree' },
    } as AxiosResponse)
    renderTree()
    fireEvent.click(await screen.findByText('repo'))

    expect(await screen.findByText(/is not a node of this project's code tree/)).toBeInTheDocument()
    levels[`${REPO}|0`] = level(REPO, [node(SRC, 'src', 'Directory', 3)], 1)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await screen.findByText('src')).toBeInTheDocument()
  })

  it('opens the way to a selected entity, past the first page of its class', async () => {
    path = {
      fqn: M(2),
      steps: [
        { parent_fqn: '', fqn: ROOT, index: 0 },
        { parent_fqn: ROOT, fqn: REPO, index: 0 },
        { parent_fqn: REPO, fqn: SRC, index: 0 },
        { parent_fqn: SRC, fqn: APP, index: 1 },
        { parent_fqn: APP, fqn: CLS, index: 0 },
        { parent_fqn: CLS, fqn: M(2), index: 2 },
      ],
    }
    renderTree(M(2))

    const target = await screen.findByText('m2')
    expect(target.closest('button')).toHaveAttribute('aria-current', 'true')
    expect(treeCalls()).toEqual(expect.arrayContaining([`${CLS}|0`, `${CLS}|2`]))
    // The rest of the way stays closed: the folder beside the path was never read.
    expect(treeCalls()).not.toContain(`${P}::directory/repo/src/b_dir|0`)
  })

  it('gives the project\'s size from its stats, not from a tree it no longer loads', async () => {
    renderTree()

    expect(await screen.findByText('13,407 files, 10,628 classes, 74,221 functions')).toBeInTheDocument()
  })

  it('shows a chain of single folders as one row and opens its last folder', async () => {
    const services = `${P}::directory/repo/services`
    const java = `${P}::directory/repo/services/src/main/java`
    levels[`${REPO}|0`] = level(REPO, [node(java, 'java', 'Directory', 1, [
      { fqn: services, name: 'services' },
      { fqn: `${services}/src`, name: 'src' },
      { fqn: `${services}/src/main`, name: 'main' },
    ])], 1)
    levels[`${java}|0`] = level(java, [node(`${P}::file/repo/services/src/main/java/X.java`, 'X.java', 'File')], 1)
    renderTree()
    fireEvent.click(await screen.findByText('repo'))

    const row = await screen.findByRole('button', { name: /services\/src\/main\/java/ })
    fireEvent.click(row)

    expect(await screen.findByText('X.java')).toBeInTheDocument()
    expect(treeCalls()).toContain(`${java}|0`)
    expect(treeCalls()).not.toContain(`${services}|0`)
  })

  it('marks the folded row current when a folder inside it is selected', async () => {
    const services = `${P}::directory/repo/services`
    const src = `${services}/src`
    const java = `${P}::directory/repo/services/src/main/java`
    levels[`${REPO}|0`] = level(REPO, [node(java, 'java', 'Directory', 1, [
      { fqn: services, name: 'services' }, { fqn: src, name: 'src' }, { fqn: `${src}/main`, name: 'main' },
    ])], 1)
    path = {
      fqn: src,
      steps: [
        { parent_fqn: '', fqn: ROOT, index: 0 },
        { parent_fqn: ROOT, fqn: REPO, index: 0 },
        { parent_fqn: REPO, fqn: java, index: 0 },
      ],
    }
    renderTree(src)

    const row = await screen.findByRole('button', { name: /services\/src\/main\/java/ })
    expect(row).toHaveAttribute('aria-current', 'true')
  })

  it('invites an analysis when the project has no tree', async () => {
    levels['|0'] = level('', [], 0)
    renderTree()

    expect(await screen.findByText('No code entities')).toBeInTheDocument()
    await waitFor(() => expect(treeCalls()).toEqual(['|0']))
  })
})
