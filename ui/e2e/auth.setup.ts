import { test as setup } from '@playwright/test';

// Signs in as the SMOKE ADMIN — the account the e2e gate provisions
// (scripts/internal/e2e-smoke.sh reads the same two variables with the same
// defaults) and the one the overflow / transcript / knowledge-search projects
// already sign in as.
//
// This used to register a fixture user and fall back to logging it in. Neither
// can work on a provisioned install: registration is closed there, so nobody ever
// created the user. Measured 2026-09-21 on the local stand: register=401,
// login=401 "Invalid email or password" — and since `desktop` and `mobile` both
// depend on this project, every one of their specs failed before its first line.
const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1';
const ADMIN_EMAIL = process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local';
const ADMIN_PASSWORD = process.env.SMOKE_ADMIN_PASSWORD || 'admin';

setup('authenticate', async ({ page }) => {
  const res = await page.request.post(`${API_BASE}/auth/login`, {
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  });
  if (!res.ok()) {
    throw new Error(`login as ${ADMIN_EMAIL} failed: ${res.status()} ${await res.text()}`);
  }
  const token: string = (await res.json()).access_token;

  // Navigate to the app and set the token in localStorage
  await page.goto('/');
  await page.evaluate((t) => {
    localStorage.setItem('ai-council-token', t);
  }, token);

  // Save storage state for reuse by other projects
  await page.context().storageState({ path: 'e2e/.auth/user.json' });
});
