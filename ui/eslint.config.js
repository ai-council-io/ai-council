import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    rules: {
      // Severity here is NOT the gate — `pnpm lint` runs with --max-warnings=0,
      // so a warning fails the build exactly like an error. Keeping this at
      // `warn` preserves the in-editor distinction (advisory vs broken) while
      // the script makes every rule load-bearing. A check that cannot fail the
      // build is decoration: this rule sat at `warn` behind a bare `eslint .`
      // and a worker agent regressed it (2026-07-27) while lint reported
      // exit 0 — the detector was present and inaudible.
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
      // `const { total: _total, ...axes } = stats` is how this codebase drops a
      // key from an object, and the discarded binding is the point of the
      // idiom — not a variable someone forgot to use. Everything else this rule
      // catches stays an error.
      '@typescript-eslint/no-unused-vars': ['error', { ignoreRestSiblings: true }],
      // Rock-solid tokens: the access-token storage key must be touched ONLY by
      // the auth modules below. Everywhere else, obtain a token via
      // getValidAccessToken()/refreshAccessToken() from '@/lib/auth-refresh' so
      // a stale token can never reach the wire. Banning the literal key makes a
      // regression (a hand-rolled localStorage read) fail lint, not production.
      'no-restricted-syntax': ['error', {
        selector: "Literal[value='ai-council-token']",
        message:
          "Don't read/write the access-token key directly. Import "
          + "getValidAccessToken / refreshAccessToken from '@/lib/auth-refresh' "
          + '(single source of truth for token freshness).',
      }],
    },
  },
  {
    // The token's owning modules (storage, refresh, logout, display) legitimately
    // name the key; tests set it up in localStorage. The guard is for everyone else.
    files: [
      '**/auth-refresh.ts',
      '**/logout.ts',
      '**/use-token-refresh.ts',
      '**/use-auth.ts',
      '**/*.test.ts',
      '**/*.test.tsx',
      'e2e/**',  // Playwright setup/specs inject the token to authenticate the browser.
    ],
    rules: {
      'no-restricted-syntax': 'off',
    },
  },
])
