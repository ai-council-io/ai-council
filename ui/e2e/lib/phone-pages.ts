/**
 * Every route the router serves, and how the phone sweep (`e2e/mobile-pages.spec.ts`) opens it.
 *
 * What this does not do: it opens each page in the state a fresh visit lands in — a list, a form,
 * an empty state. A dialog, an expanded row or an opened entity is measured only where a spec
 * opens it on purpose (the workspace task in `mobile.spec.ts`, the code entity in
 * `mobile-pages.spec.ts`).
 *
 * The keys are route patterns exactly as `matchableRoutePaths(router.routes)` prints them, and
 * `src/app/phone-pages.test.ts` fails when the router serves a pattern that is in neither table —
 * a page added later is swept, or it says here why not. Kept free of Playwright and React imports
 * so that gate can read it.
 */

/** Placeholders a sweep fills from what it discovered on the stand. */
export interface PhoneSubjects {
  project: string
  job?: string
  role?: string
  user?: string
}

/** Route pattern → the address the sweep opens; `null` subject parts make the page skip, saying why. */
export const SWEPT: Record<string, (s: PhoneSubjects) => string | null> = {
  '/': () => '/',
  '/telemetry': () => '/telemetry',
  '/profile': () => '/profile',
  '/settings/forges': () => '/settings/forges',
  '/settings/vms': () => '/settings/vms',
  '/settings/backends': () => '/settings/backends',
  '/settings/ticket-sources': () => '/settings/ticket-sources',
  '/settings/editions': () => '/settings/editions',
  '/admin/access': () => '/admin/access',
  '/admin/access/users/:userId': (s) => (s.user ? `/admin/access/users/${s.user}` : null),
  '/admin/roles/:roleId': (s) => (s.role ? `/admin/roles/${s.role}` : null),
  '/admin/branch-sweeps': () => '/admin/branch-sweeps',
  '/admin/system-health': () => '/admin/system-health',
  '/workspace': () => '/workspace',
  // The hub with the New task dialog open over it.
  '/workspace/new-task': () => '/workspace/new-task',
  '/projects/:id': (s) => `/projects/${s.project}`,
  '/projects/:id/analysis/:jobId': (s) => (s.job ? `/projects/${s.project}/analysis/${s.job}` : null),
  '/projects/:id/code': (s) => `/projects/${s.project}/code`,
  '/projects/:id/graph': (s) => `/projects/${s.project}/graph`,
  '/projects/:id/branches': (s) => `/projects/${s.project}/branches`,
  '/projects/:id/review': (s) => `/projects/${s.project}/review`,
  '/projects/:id/quality': (s) => `/projects/${s.project}/quality`,
  '/projects/:id/compliance': (s) => `/projects/${s.project}/compliance`,
  '/projects/:id/conventions/:conventionSlug?': (s) => `/projects/${s.project}/conventions`,
  '/projects/:id/knowledge/:entryType?/:entryId?': (s) => `/projects/${s.project}/knowledge`,
  '/projects/:id/knowledge-review': (s) => `/projects/${s.project}/knowledge-review`,
  '/projects/:id/defects/:defectId?': (s) => `/projects/${s.project}/defects`,
  '/projects/:id/tickets/:ticketId?': (s) => `/projects/${s.project}/tickets`,
  '/projects/:id/chat': (s) => `/projects/${s.project}/chat`,
  '/projects/:id/settings/general': (s) => `/projects/${s.project}/settings/general`,
  '/projects/:id/settings/repositories': (s) => `/projects/${s.project}/settings/repositories`,
  '/projects/:id/settings/friends': (s) => `/projects/${s.project}/settings/friends`,
  '/projects/:id/settings/smell-exclusions': (s) => `/projects/${s.project}/settings/smell-exclusions`,
  '/projects/:id/settings/quality': (s) => `/projects/${s.project}/settings/quality`,
  '/projects/:id/settings/ai-chat': (s) => `/projects/${s.project}/settings/ai-chat`,
  '/projects/:id/settings/code-review': (s) => `/projects/${s.project}/settings/code-review`,
  '/projects/:id/settings/knowledge-review': (s) => `/projects/${s.project}/settings/knowledge-review`,
  '/projects/:id/settings/ticket-distill': (s) => `/projects/${s.project}/settings/ticket-distill`,
  '/projects/:id/settings/scheduled-analysis': (s) => `/projects/${s.project}/settings/scheduled-analysis`,
  '/projects/:id/settings/deployment': (s) => `/projects/${s.project}/settings/deployment`,
  '/projects/:id/settings/backup': (s) => `/projects/${s.project}/settings/backup`,
  '/projects/:id/settings/danger': (s) => `/projects/${s.project}/settings/danger`,
}

/** Route pattern → why the sweep does not open it. */
export const NOT_SWEPT: Record<string, string> = {
  '/projects/:id/settings': 'redirects to its first section, settings/general, which is swept',
  '/admin/users': 'redirects to /admin/access, which is swept',
  '/admin/companies': 'redirects to /admin/access, which is swept',
  '/admin/members': 'redirects to /admin/access, which is swept',
  '/admin/roles': 'redirects to /admin/access, which is swept',
  '/projects/:id/chat/:conversationId':
    'a conversation is the chat page with its history loaded; opening one would need a conversation on the stand, and the page frame is /projects/:id/chat',
  '/workspace/tasks/:id': 'measured mode by mode in mobile.spec.ts ("every mode of a task fits the phone")',
}
