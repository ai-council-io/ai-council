import fs from 'node:fs'
import type { Page } from '@playwright/test'
import type { KnowledgeAccessItem, KnowledgeAccessResponse } from '../../src/features/telemetry/types/telemetry'

/**
 * Eight "Most-read knowledge" rows with titles as long as this base's, in place of the real answer.
 *
 * WHAT THIS DOES NOT DO: it creates nothing on the stand. `GET …/telemetry/knowledge-access` and
 * `POST …/knowledge-claims` are answered in the browser, so the panel draws entries nobody read and
 * opening one leads to an entry the server does not have. Use it for what the ROW draws, never for
 * the entry behind it.
 *
 * Why substitute rather than find: the smoke project the e2e gate builds has no reads, so its panel
 * draws nothing; and the defect this exists for (knowledge/note/352afbc0758a4059a738ad7b816f73b1 —
 * the title squeezed to 44–76 px of a phone row) needs titles longer than a phone row, in a panel
 * that has rows. The review marks are the producer's own, saved from the gateway
 * (`src/features/knowledge/lib/__fixtures__/review-claims.json`).
 */
export const MOST_READ_TITLES = [
  'Serena — Executive Overview of the language-server toolkit and how agents drive it',
  'Serena — Technology Stack, Packaging and the release pipeline that builds the wheels',
  'Serena REPL Interface — Facades, ApiScope and the commands a session can run',
  'Serena — Repository Anatomy and Complete Module Map of every package and script',
  'Serena Tool System — Registry, Markers, Exposure Rules and the tools an agent sees',
  'SolidLSP — Synchronous LSP Client Framework and how a crashed backend is restarted',
  'Serena — Runtime Component Architecture (Mermaid) from the CLI to the language servers',
  'Mechanism — Tool Exposure Resolution (base context, mode overlays and project overrides)',
]

const TYPES = ['note', 'note', 'decision', 'note', 'changelog', 'note', 'diagram', 'decision']

function fixtureClaims(): Record<string, unknown> {
  const saved = JSON.parse(
    fs.readFileSync('src/features/knowledge/lib/__fixtures__/review-claims.json', 'utf-8'),
  ) as Record<string, { claim?: unknown }>
  return { outdated: saved.outdated.claim, other_code: saved.other_code_description.claim }
}

/** Serve the rows to the panel of `projectId`, with two of them marked by review. */
export async function serveMostRead(page: Page, projectId: string, ready?: Promise<void>): Promise<void> {
  const now = Math.floor(Date.now() / 1000)
  const items: KnowledgeAccessItem[] = MOST_READ_TITLES.map((title, i) => ({
    fqn: `${projectId}::knowledge/${TYPES[i]}/e2e-most-read-${i}`,
    title,
    type: TYPES[i],
    access_count: 120 - i * 9,
    last_at: now - (i + 1) * 3600,
    tool_count: 20,
    // One row only ever asked for, so the depth column draws its blank; the others pushed.
    hook_count: i === 7 ? 0 : 100 - i * 9,
    unreportable_hook_count: 0,
    silent_client_hook_count: 0,
    shown_whole: i === 7 ? 0 : 40,
    shown_quoted: i === 7 ? 0 : 20,
    shown_named: 0,
    not_shown: 0,
  }))
  const body: KnowledgeAccessResponse = {
    items,
    vanished_count: 0,
    vanished_access_count: 0,
    not_knowledge_count: 0,
    not_knowledge_access_count: 0,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: now - 30 * 86_400,
  }
  const claims = fixtureClaims()
  const marked: Record<string, unknown> = { [items[3].fqn]: claims.outdated, [items[5].fqn]: claims.other_code }

  await page.route(/\/api\/v1\/telemetry\/knowledge-access(\?|$)/, async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    await ready
    return route.fulfill({ json: body })
  })
  await page.route(/\/api\/v1\/projects\/[^/]+\/knowledge-claims$/, (route) => {
    const asked = (route.request().postDataJSON()?.entry_fqns ?? []) as string[]
    const answer = Object.fromEntries(asked.filter((fqn) => fqn in marked).map((fqn) => [fqn, marked[fqn]]))
    return route.fulfill({ json: { claims: answer, visible: asked.length } })
  })
}
