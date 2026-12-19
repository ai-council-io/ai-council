import { randomUUID } from 'node:crypto'
import { expect, request, type APIRequestContext, type FullConfig, type Page } from '@playwright/test'
import type { RequirementCoverageReport } from '../../src/features/knowledge/api/use-requirement-coverage'
import { splitEntryAddress } from '../../src/features/knowledge/lib/entry-link'
import type { KnowledgeAccessItem } from '../../src/features/telemetry/types/telemetry'

const title = 'Порядок чтения длинного решения'
const content = [
  '## Как устроено чтение',
  'При переходе к записи область чтения сохраняет место в списке. Длинный текст остаётся доступен при любом размере окна.',
  '- Откройте запись из списка.\n- Прочитайте текст и вернитесь к выбранной строке.',
  ...Array.from({ length: 28 }, (_, i) =>
    `### Раздел ${i + 1}\n\n${'Ширина абзаца следует за шириной доступной области чтения. '.repeat(5)}`),
].join('\n\n')

async function writeEntry(api: APIRequestContext, path: string, type: 'decision' | 'note', name: string) {
  const res = await api.post(`${path}/knowledge`, { data: { title: name, type, content, format: 'markdown' } })
  expect(res.status(), `Create geometry fixture ${type}: ${await res.text()}`).toBe(201)
  return (await res.json()).fqn as string
}

export async function loginGeometry(api: APIRequestContext): Promise<string> {
  const res = await api.post('/api/v1/auth/login', { data: {
    email: process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local',
    password: process.env.SMOKE_ADMIN_PASSWORD || 'admin',
  } })
  expect(res.status(), 'Sign in for the geometry test').toBe(200)
  return (await res.json()).access_token
}

async function authenticate(baseURL: string) {
  const anonymous = await request.newContext({ baseURL, timeout: 15_000 })
  try {
    const token = await loginGeometry(anonymous)
    const api = await request.newContext({ baseURL, timeout: 15_000, extraHTTPHeaders: { Authorization: `Bearer ${token}` } })
    return { api, token }
  } finally {
    await anonymous.dispose()
  }
}

async function cleanProject(api: APIRequestContext, path: string, name: string) {
  const res = await api.delete(path, { data: { confirm_name: name } })
  expect(res.status(), `Delete geometry fixture ${path}`).toBe(202)
  await expect.poll(async () => (await api.get(path)).status(), {
    intervals: [1_000, 2_000, 5_000], timeout: 60_000, message: `Wait for geometry fixture purge ${path}`,
  }).toBe(404)
}

export default async function setup(config: FullConfig) {
  const { KNOWLEDGE_GEOMETRY_PROJECT: project, KNOWLEDGE_GEOMETRY_DECISION: decision } = process.env
  if (project && decision) return
  if (project || decision) throw new Error('Provide both geometry fixture IDs or leave both empty to seed a project')
  const baseURL = config.projects.find(p => p.name === 'knowledge-geometry')?.use.baseURL
  if (!baseURL) throw new Error('Geometry project needs a deployed UI URL')
  const { api, token } = await authenticate(baseURL)
  let path: string | undefined
  const name = `Knowledge geometry smoke ${randomUUID()}`
  const teardown = async () => {
    try {
      if (path) await cleanProject(api, path, name)
    } finally {
      await api.dispose()
    }
  }
  try {
    const res = await api.post('/api/v1/projects', { data: { name } })
    expect(res.status(), `Create project for geometry fixture: ${await res.text()}`).toBe(201)
    const { id } = await res.json()
    path = `/api/v1/projects/${id}`
    await seedEntries(api, path, id)
    process.env.KNOWLEDGE_GEOMETRY_PROJECT = id
    process.env.KNOWLEDGE_GEOMETRY_TITLE = title
    // Login reads a shared account preference. Use the same company scope as the writer of the fixture.
    process.env.KNOWLEDGE_GEOMETRY_ACCESS_TOKEN = token
    return teardown
  } catch (error) {
    await teardown()
    throw error
  }
}

async function seedEntries(api: APIRequestContext, path: string, projectId: string) {
  const anchor = await writeEntry(api, path, 'note', `${title} — место в списке`)
  for (let i = 1; i <= 16; i++) {
    await writeEntry(api, path, 'note', `Запись о проверке длинного списка ${i}`)
  }
  const fqn = await writeEntry(api, path, 'decision', title)
  const entry = splitEntryAddress(projectId, fqn)
  if (entry?.type !== 'decision') throw new Error(`Unrecognized geometry decision address: ${fqn}`)
  process.env.KNOWLEDGE_GEOMETRY_SEEDED_FQN = fqn
  process.env.KNOWLEDGE_GEOMETRY_DECISION = entry.id
  process.env.KNOWLEDGE_GEOMETRY_ANCHOR = anchor
}

export async function showGeometrySummaries(page: Page, fqn: string) {
  const requirement = {
    id: 'R-DS-1', title: 'The reading pane fits', fqn, status: 'implemented', items: [], tests: [],
  }
  const item: KnowledgeAccessItem = {
    access_count: 1, tool_count: 1, hook_count: 0, last_at: 1_767_225_600,
    title, fqn, type: 'decision', unreportable_hook_count: 0, silent_client_hook_count: 0,
    shown_whole: 0, shown_quoted: 0, shown_named: 0, not_shown: 0,
  }
  const coverage: RequirementCoverageReport = {
    requirements: [requirement], unknown_references: [], duplicates: [], untested: [], unnamed: [],
    no_open_item: [], items_without_status: [], tested_but_not_implemented: [], unreadable_files: [],
    untested_unknown: '', reason: '', items_read: 0,
  }
  // The actual project and Markdown come from the API. Only the side summaries are fixed inputs.
  await page.route(/\/api\/v1\/projects\/[^/]+\/requirements\/coverage$/, route => route.fulfill({ json: coverage }))
  await page.route(/\/api\/v1\/telemetry\/knowledge-access(\?|$)/, async route => {
    const response = await route.fetch()
    expect(response.ok(), 'Most-read response').toBeTruthy()
    await route.fulfill({ response, json: { ...await response.json(), items: [item] } })
  })
}
