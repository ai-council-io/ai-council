import { createHash } from 'node:crypto'
import type { BrowserContext } from '@playwright/test'
import type { KnowledgeDetail, KnowledgeItem, KnowledgeListResponse } from '../../src/types/api'
import { entryAddress, knowledgeListHref } from '../../src/features/knowledge/lib/entry-link'

const projectId = '00000000-0000-4000-8000-000000000033'
export const listPath = knowledgeListHref(projectId)
export const visualTime = '2026-12-15T12:00:00Z'
export const visualPageSize = 100
const stamp = '2026-12-01T10:00:00Z'
const numbered = (size: number, label: string) => Array.from({ length: size }, (_, i) => `${label}${i + 1}`)
const longEnglish = 'Design decision for a workspace that needs to keep the reader’s place. '.repeat(9).slice(0, 500)
const longRussian = 'Согласованное решение о рабочей области и сохранении позиции чтения. '.repeat(9).slice(0, 500)
const tags = [...numbered(29, 'design-'), 'exact30']

function item(index: number, options: Partial<KnowledgeItem> = {}): KnowledgeItem {
  const type = options.type ?? 'note'
  return {
    fqn: entryAddress(projectId, type, index.toString(16).padStart(32, '0')),
    type, title: `Запись ${index} · Knowledge layout example`, format: 'markdown', tags: [],
    linked_count: 0, created_at: stamp, updated_at: stamp, deleted_at: null,
    ...options,
  }
}

export const featured = item(1, {
  type: 'decision', title: longRussian, tags: ['status-open', 'defect-severity-major', ...tags],
  line_unmeasured: 'Рабочая ветка автора не определена',
})
export const diagram = item(2, { type: 'diagram', format: 'mermaid', title: 'Порядок чтения · Reading flow', tags: ['diagram'] })
const tableHeader = numbered(24, 'Column ')
const tableLine = (cells: string[]) => `| ${cells.join(' | ')} |`
export const firstParagraph = 'Начало статьи · Start of the article'
export const lastParagraph = 'Конец статьи · End of the article'
const markdown = [
  `## ${firstParagraph}`,
  `Path: \`packages/workspace/${'x'.repeat(256)}/manifest.json\`.`,
  '[Read the fixture diagram](#reading-flow)',
  [tableLine(tableHeader), tableLine(tableHeader.map(() => '---')), tableLine(numbered(24, 'Value '))].join('\n'),
  '```typescript\nconst selected = entries.find((entry) => entry.id === selectedId)\n```',
  ...numbered(20, 'Раздел ').map((title) => `### ${title}\n\nThe reader should be able to reach the next section.`),
  `## ${lastParagraph}`,
].join('\n\n')

const rows = [featured, diagram, item(3, { title: longEnglish, tags: ['layout', 'reading'] }),
  item(4, { tags: numbered(5, 'tag-') }), item(5, { title: 'Duplicate title' }),
  item(6, { title: 'Duplicate title' }),
  ...Array.from({ length: 2 * visualPageSize - 5 }, (_, i) => {
    const index = i + 7
    if (index === visualPageSize) return item(index, { title: `${longEnglish} projectAlpha` })
    if (index === visualPageSize + 1) return item(index, { title: `${longEnglish} projectBeta` })
    return item(index)
  }),
]
export const visualTotal = rows.length
export const lastTitle = rows.at(-1)!.title
export const nextPageEntry = rows[visualPageSize]

function listing(params: URLSearchParams): KnowledgeListResponse {
  const offset = Number(params.get('offset') ?? 0)
  const limit = Number(params.get('limit') ?? visualPageSize)
  const term = params.get('name_match')?.toLowerCase()
  const drafts = params.get('only_my_drafts') === 'true'
  const hits = drafts ? [] : rows.filter((entry) => !term || entry.title.toLowerCase().includes(term) || entry.tags.includes(term))
  const entries = hits.slice(offset, offset + limit)
  return {
    entries, offset, limit, total: hits.length, base_total: drafts ? 0 : rows.length,
    has_more: offset + entries.length < hits.length,
    by_type: Object.fromEntries(['decision', 'diagram', 'note'].map((type) => [type, hits.filter((entry) => entry.type === type).length])),
  }
}

function detail(entry: KnowledgeItem): KnowledgeDetail {
  const content = entry === featured ? markdown : entry === diagram
    ? 'flowchart LR\n  A[Открыть список] --> B[Read entry] --> C[Вернуться]'
    : 'A short entry for the visual fixture.'
  return { ...entry, affected_patterns: [], content }
}

const requirements = {
  requirements: [], unknown_references: [], duplicates: [], untested: [], unnamed: [],
  no_open_item: [], items_without_status: [], tested_but_not_implemented: [], unreadable_files: [],
  untested_unknown: '', reason: 'no requirements', items_read: 0,
}
const permissions = {
  user_id: 'visual-owner', company_id: 'visual-company', is_platform_admin: true,
  is_company_manager: false, access_enabled: true, permissions: [],
}
const responses: Record<string, unknown> = {
  '/auth/me/permissions': permissions,
  '/companies': { companies: [] },
  '/companies/active': null,
  [`/projects/${projectId}`]: { id: projectId, name: 'Design system fixture', owner_id: 'visual-owner', repositories: [] },
  [`/projects/${projectId}/branches`]: { branches: [] },
  [`/projects/${projectId}/requirements/coverage`]: requirements,
  '/telemetry/knowledge-access': { items: [], total: 0, reads: 0 },
}

export const fixtureHash = createHash('sha256')
  .update(JSON.stringify({ knowledge: rows.map(detail), responses })).digest('hex')

function responseFor(path: string, params: URLSearchParams): unknown {
  if (path === listPath) return listing(params)
  if (path.startsWith(`${listPath}/`)) {
    const entry = rows.find((row) => row.fqn === path.slice(listPath.length + 1))
    if (entry) return detail(entry)
  }
  return responses[path]
}

/** Replays fixture reads against the real UI. Unexpected API calls are reported and stay local. */
export async function replayKnowledge(context: BrowserContext, origin: string) {
  const unexpected = new Set<string>()
  await context.addInitScript(() => {
    const claims = btoa(JSON.stringify({ exp: 2_000_000_000 }))
    localStorage.setItem('ai-council-token', `fixture.${claims}.unsigned`)
    localStorage.setItem('ai-council-user', JSON.stringify({ name: 'Visual tester', email: 'visual@example.test', role: 'admin' }))
    localStorage.setItem('ui-store', JSON.stringify({ state: { theme: 'system' }, version: 0 }))
  })
  await context.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    if (!url.pathname.startsWith('/api/')) return route.continue()
    const path = decodeURIComponent(url.pathname).replace(/^\/api\/v1/, '')
    const response = request.method() === 'GET' ? responseFor(path, url.searchParams) : undefined
    if (response !== undefined) return route.fulfill({ json: response })
    if (request.method() === 'GET' && url.pathname === process.env.KNOWLEDGE_VISUAL_PUBLIC_GET && !url.search) {
      return route.continue({ headers: { accept: 'application/json' } })
    }
    unexpected.add(`${request.method()} ${path}`)
    return route.fulfill({ status: 501, json: { detail: 'No visual fixture for this request' } })
  })
  return unexpected
}
