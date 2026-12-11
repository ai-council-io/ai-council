/**
 * The app's colour tokens as `index.css` ships them, for tests that judge colours.
 *
 * Read from the file on disk, not from a `?raw` import: vitest runs with `css: false`, so a
 * stylesheet import comes back EMPTY and a gate would find no tokens and pass while checking
 * nothing. Reading the file needs node types, which belong to `tsconfig.node.json` — that is
 * why this helper and the tests using it live in `ui/tests/`, not beside the code.
 */
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseOklch, type Oklch } from '../src/lib/color'

export const UI_SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'src')
export const INDEX_CSS = readFileSync(join(UI_SRC, 'index.css'), 'utf8')

function parseTokens(block: string): Record<string, Oklch> {
  const out: Record<string, Oklch> = {}
  const re = /--color-([a-z0-9-]+):\s*(oklch\([^)]*\))/g
  let m: RegExpExecArray | null
  while ((m = re.exec(block)) !== null) {
    const value = parseOklch(m[2])
    if (value) out[m[1]] = value
  }
  return out
}

/** Token name (without `--color-`) → value, for the light theme and the dark one. */
export function themeBlocks(): { light: Record<string, Oklch>; dark: Record<string, Oklch> } {
  const themeStart = INDEX_CSS.indexOf('@theme {')
  const themeEnd = INDEX_CSS.indexOf('}', themeStart)
  const darkStart = INDEX_CSS.indexOf('.dark {')
  const darkEnd = INDEX_CSS.indexOf('}', darkStart)
  const light = parseTokens(INDEX_CSS.slice(themeStart, themeEnd))
  // Dark mode overrides a subset; anything it does not name keeps the light value.
  return { light, dark: { ...light, ...parseTokens(INDEX_CSS.slice(darkStart, darkEnd)) } }
}
