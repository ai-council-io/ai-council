// Command-palette prefix parsing — pure, and kept out of CommandPalette.tsx
// so that file exports only its component (Fast Refresh).

export type PaletteMode = 'tasks' | 'actions' | 'files' | 'conventions' | 'knowledge' | 'mixed'


export interface ParsedInput {
  mode: PaletteMode
  query: string
}


const PREFIX_TABLE: Record<string, PaletteMode> = {
  't:': 'tasks',
  'f:': 'files',
  'c:': 'conventions',
  'k:': 'knowledge',
}


export function parsePrefix(raw: string): ParsedInput {
  if (raw.startsWith('>')) {
    return { mode: 'actions', query: raw.slice(1).trim() }
  }
  if (raw.length >= 2 && raw.charAt(1) === ':') {
    const head = raw.slice(0, 2).toLowerCase()
    const mode = PREFIX_TABLE[head]
    if (mode) return { mode, query: raw.slice(2).trim() }
  }
  return { mode: 'mixed', query: raw.trim() }
}
