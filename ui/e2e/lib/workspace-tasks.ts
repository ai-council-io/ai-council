import fs from 'node:fs'
import type { APIRequestContext, Page } from '@playwright/test'

/**
 * Tasks whose text is longer than any list they are drawn in.
 *
 * WHAT THIS DOES NOT DO: it does not create anything on the stand. The answer of
 * `GET /api/v1/tasks` is replaced in the browser, so the lists draw two tasks
 * nobody owns; opening one of them leads to a task the server does not have. Use
 * it for what the LISTS draw, never for the task page.
 *
 * Why substitute rather than find: the overflow it exists to catch (2026-10-21, a
 * 835 px row in a 255 px task list) needs a name long enough to be wider than the
 * list. The tasks on a stand are whatever people named them; a check that waits
 * for someone to type a long name is a check that is green by luck.
 */
export const LONG_NAME =
  'Move customer subscriptions to the new billing engine and rework every renewal notification'
export const LONG_BRANCH =
  'feature/PROJ-10640-move-customer-subscriptions-to-the-new-billing-engine-and-rework-renewal-notifications'

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'

export function storedToken(): string | undefined {
  try {
    const state = JSON.parse(fs.readFileSync('e2e/.auth/user.json', 'utf-8'))
    return state.origins?.[0]?.localStorage?.find(
      (item: { name: string; value: string }) => item.name === 'ai-council-token',
    )?.value
  } catch {
    return undefined
  }
}

export async function getJson(request: APIRequestContext, path: string): Promise<Record<string, unknown>> {
  const token = storedToken()
  const res = await request.get(`${API_BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  // A refused listing is a broken sign-in or stand, not "nothing there".
  if (!res.ok()) throw new Error(`GET ${path} failed: ${res.status()} ${await res.text()}`)
  return res.json()
}

/** The first project the signed-in user can list — the synthetic tasks belong to it. */
export async function firstProjectId(request: APIRequestContext): Promise<string | null> {
  const body = await getJson(request, '/projects')
  const projects = (body.projects ?? body) as { id: string }[]
  return Array.isArray(projects) && projects.length > 0 ? projects[0].id : null
}

/** The first REAL task of the signed-in user, for the pages that need one the server holds. */
export async function firstTaskId(request: APIRequestContext): Promise<string | null> {
  const body = await getJson(request, '/tasks')
  const tasks = (body.tasks ?? []) as { id: string }[]
  return tasks.length > 0 ? tasks[0].id : null
}

/** Serve two long-named tasks of `projectId` in place of the real task list. */
export async function serveLongTasks(page: Page, projectId: string): Promise<void> {
  const now = Math.floor(Date.now() / 1000)
  const base = {
    user_id: 'e2e',
    project_id: projectId,
    vm_id: '',
    base_commit: '',
    stand_path: '',
    backend_config: { provider: 'claude-code' },
    created_at: now - 3600,
    updated_at: now - 60,
    error_message: null,
    mr_provider_id: '',
    mr_state: '',
    mr_web_url: '',
    mr_target_branch: '',
    mr_last_polled_at: 0,
  }
  const tasks = [
    {
      ...base,
      id: 'e2e00000-0000-4000-8000-000000000001',
      name: LONG_NAME,
      branch: LONG_BRANCH,
      status: 'active',
      repo_state: {
        'customer-billing-service': {
          base_commit: 'a', mr_provider_id: '10640', mr_state: 'open', mr_web_url: 'https://forge.example/mr/10640',
        },
        'customer-notification-gateway': {
          base_commit: 'b', mr_provider_id: '10641', mr_state: 'merged', mr_web_url: 'https://forge.example/mr/10641',
        },
      },
    },
    {
      ...base,
      id: 'e2e00000-0000-4000-8000-000000000002',
      name: null,
      branch: LONG_BRANCH + '-follow-up',
      status: 'active',
      repo_state: {},
    },
  ]
  // Only the list itself — `/tasks/<id>/…` and the task's own reads go to the server.
  await page.route(/\/api\/v1\/tasks(\?[^/]*)?$/, (route) =>
    route.request().method() === 'GET'
      ? route.fulfill({ json: { tasks } })
      : route.continue(),
  )
}
