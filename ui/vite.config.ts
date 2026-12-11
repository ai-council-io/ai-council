/// <reference types="vitest" />
import { defineConfig, type Plugin, type Rollup } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'
import { describeViolations, judgeChunks, LAZY_DIAGRAM_ENGINE_CEILINGS_KB } from './tooling/chunk-budget'
import { thirdPartyNotices } from './tooling/third-party-notices'

/**
 * Fails the build on a chunk over its size limit (ADR-122, amended by ADR-176).
 *
 * The same measure as Vite's own warning, which is one line in a long build log — it had been
 * printing there with a 1.35 MB task page and a 1.28 MB entry bundle behind it. An error is
 * the form that gets read. The rule itself, and what it cannot see, lives in
 * `tooling/chunk-budget.ts`, where it is unit-tested.
 */
function chunkBudget(): Plugin {
  let limitKb = 500
  return {
    name: 'ai-council:chunk-budget',
    apply: 'build',
    configResolved(config) {
      limitKb = config.build.chunkSizeWarningLimit
    },
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((out): out is Rollup.OutputChunk => out.type === 'chunk')
      const violations = judgeChunks(chunks, { limitKb, lazyEngineCeilingsKb: LAZY_DIAGRAM_ENGINE_CEILINGS_KB })
      if (violations.length > 0) this.error(describeViolations(violations))
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), chunkBudget(), thirdPartyNotices()],
  build: {
    rollupOptions: {
      output: {
        // React and the router change far less often than the app, so their own chunk
        // stays cached across deploys instead of riding in the entry bundle.
        manualChunks(id) {
          if (/[\\/]node_modules[\\/](react|react-dom|scheduler|react-router)[\\/]/.test(id)) {
            return 'react-vendor'
          }
          return undefined
        },
      },
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    exclude: ['e2e/**', 'node_modules/**'],
    // Chosen from a measurement, not from taste (AF-300).
    //
    // vitest's default is 5 000 ms, and it was never picked — it was inherited. Measured
    // 2026-08-26 over the whole suite on this machine (16 cores), per-test durations:
    //
    //                       idle          under 2x CPU oversubscription
    //     p50                19 ms         32 ms
    //     p90               310 ms        464 ms
    //     p99             1 058 ms      1 892 ms
    //     slowest         3 008 ms      3 839 ms      contention factor 2.3x - 3.2x
    //
    // So the heaviest page renders sit 1.2-2.2 s idle, and ordinary contention — several
    // agent sessions on one machine, which is this machine's normal state — lands them at
    // 3-6 s against a 5 s ceiling. The failures that produces are REAL timeouts and
    // completely meaningless: a full run gave 3 failures, a re-run of the same two files
    // gave 10, and one of those files alone gave 23/23 green. A red list that changes
    // between runs teaches everyone to ignore red, and a genuine regression then rides
    // inside the noise. Reproduced here deliberately: full suite + 16 busy loops =>
    // `Test timed out in 5000ms` x3; the same load with the ceiling lifted => 2 020 passed,
    // slowest 3 839 ms, nothing within 20 % of 5 000.
    //
    // 20 000 ms is ~5x the worst loaded duration observed and still kills a genuine hang.
    //
    // WHAT THIS GIVES UP, since a ceiling is not free: a test that becomes slow ON ITS OWN
    // now goes unnoticed up to 20 s rather than 5 s. That loss is smaller than it sounds —
    // the old ceiling fired on machine load, not on slowness, so it was not answering that
    // question either — but it is real, and nothing here replaces it. There is no
    // load-independent timing instrument in this stack: any wall-clock gate conflates "the
    // code got slower" with "another process took the CPU". The distribution above is the
    // baseline a future reader compares against by hand; that is the whole mechanism.
    //
    // hookTimeout is deliberately left at its default: no hook timeout has ever been
    // observed here, and changing an unmeasured number is how the 5 000 got in.
    testTimeout: 20_000,
  },
})
