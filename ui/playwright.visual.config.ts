import { existsSync, realpathSync } from 'node:fs'
import { basename, dirname, join, resolve, sep } from 'node:path'
import { defineConfig } from '@playwright/test'

function realLocation(path: string): string {
  if (existsSync(path)) return realpathSync(path)
  return join(realLocation(dirname(path)), basename(path))
}

const outputDir = resolve(process.env.KNOWLEDGE_VISUAL_OUTPUT || 'test-results/knowledge-visual')
const reference = process.env.KNOWLEDGE_VISUAL_REFERENCE
if (reference) {
  const baseline = realpathSync(reference)
  const dir = realLocation(outputDir)
  if (dir === baseline || baseline.startsWith(`${dir}${sep}`) || dir.startsWith(`${baseline}${sep}`)) {
    throw new Error('The visual reference and Playwright output must be separate directories')
  }
}

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/knowledge-visual.ts',
  outputDir,
  workers: 1,
  timeout: 120_000,
  use: {
    actionTimeout: 10_000,
    screenshot: 'only-on-failure',
    baseURL: process.env.KNOWLEDGE_VISUAL_URL || 'http://localhost',
    channel: 'chrome',
    launchOptions: {
      ignoreDefaultArgs: ['--hide-scrollbars'],
      args: ['--disable-gpu', '--disable-lcd-text', '--disable-partial-raster', '--force-color-profile=srgb'],
    },
  },
})
