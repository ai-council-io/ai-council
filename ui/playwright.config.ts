import { defineConfig, type Project } from '@playwright/test';

// Specs that run under their OWN project — their own viewport and sign-in, and a
// caller in the e2e gate that hands them their subject. The catch-all `desktop`
// project ignores exactly the specs these claim, DERIVED from this list rather
// than restated beside it: when `knowledge-search` was added, the hand-kept
// ignore regex was not extended, so `desktop` ran that spec a second time, without
// the subject the gate hands it, and timed out in its discovery (2026-09-21).
const dedicated: Project[] = [
  {
    // The workspace transcript leg of the e2e gate (scripts/internal/
    // browser-transcript-leg.sh). No `setup` dependency and no stored state
    // on purpose: it signs in as the OWNER of the task the gate just built.
    name: 'transcript',
    use: { viewport: { width: 1600, height: 1000 } },
    testMatch: /transcript\.spec\.ts/,
  },
  {
    // The geometry gate (AF-303). No `setup` dependency: it signs in as the smoke
    // admin itself, because it needs the token in-process to discover its own
    // subject through the API.
    name: 'overflow',
    use: { viewport: { width: 1920, height: 1080 } },
    testMatch: /overflow\.spec\.ts/,
  },
  {
    // The human's knowledge search (AF-118). Same shape as `overflow` and for the
    // same reason. Its subject is a title the typed string is absent from — the one
    // row a client-side substring filter cannot produce. The e2e gate plants it and
    // hands it over (KNOWLEDGE_SEARCH_SUBJECT); run by hand without it, the spec
    // discovers one on the stand.
    name: 'knowledge-search',
    use: { viewport: { width: 1600, height: 1000 } },
    testMatch: /knowledge-search\.spec\.ts/,
  },
  {
    // An instrument for a stand with a base of real size, not a gate: it skips, saying why,
    // without RESPONSIVENESS_PROJECT / RESPONSIVENESS_API_TOKEN or on a small base.
    name: 'knowledge-responsiveness',
    use: { viewport: { width: 1920, height: 1080 } },
    testMatch: /knowledge-responsiveness\.spec\.ts/,
    timeout: 120000,
  },
  {
    name: 'knowledge-geometry',
    use: {
      baseURL: process.env.KNOWLEDGE_GEOMETRY_URL || 'http://localhost',
      channel: 'chrome',
      viewport: { width: 1280, height: 800 },
      deviceScaleFactor: 1,
      launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] },
    },
    testMatch: /knowledge-geometry\.spec\.ts/,
    timeout: 90000,
  },
  {
    name: 'mobile',
    use: {
      viewport: { width: 375, height: 812 },
      storageState: 'e2e/.auth/user.json',
    },
    dependencies: ['setup'],
    // mobile.spec.ts — chosen pages and states; mobile-pages.spec.ts — every page the router serves.
    testMatch: /mobile(-pages)?\.spec\.ts/,
  },
];

export default defineConfig({
  testDir: './e2e',
  globalSetup: process.env.KNOWLEDGE_GEOMETRY_CI === '1' ? './e2e/lib/knowledge-geometry-fixture.ts' : undefined,
  timeout: 30000,
  use: {
    baseURL: 'http://localhost',
    screenshot: 'only-on-failure',
  },
  projects: [
    // Signs in as the smoke admin and stores the session `desktop` and `mobile` reuse.
    { name: 'setup', testMatch: /auth\.setup\.ts/ },
    {
      name: 'desktop',
      use: {
        viewport: { width: 1920, height: 1080 },
        storageState: 'e2e/.auth/user.json',
      },
      dependencies: ['setup'],
      testIgnore: dedicated.flatMap((p) => (p.testMatch === undefined ? [] : [p.testMatch].flat())),
    },
    ...dedicated,
  ],
});
