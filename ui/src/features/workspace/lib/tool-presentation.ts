import {
  Code2,
  FileEdit,
  FilePlus,
  FileText,
  FolderTree,
  Search,
  Terminal,
  Wrench,
  type LucideIcon,
} from 'lucide-react'


// --------------------------------------------------------------------------- #
// tool-presentation — pure helpers that map tool-call payloads to display    #
// primitives (T6.4, P6, ADR-025).                                             #
//                                                                             #
// Tool name vocabulary mirrors Claude Code's tool registry. The bridge       #
// (T6.7) will deliver `tool_start.tool` strings exactly as produced by the   #
// runner, so this table needs to stay aligned with the upstream tool        #
// names. Future runners (Codex, Gemini) may use different names — extend    #
// the table when their tool sets land.                                       #
// --------------------------------------------------------------------------- #


/** Tools that should render the compact diff-summary card on completion
 *  (T6.4 Edit-class). */
const EDIT_CLASS_TOOLS: ReadonlySet<string> = new Set([
  'Edit',
  'MultiEdit',
  'Write',
  'NotebookEdit',
])


export function isEditClassTool(tool: string): boolean {
  return EDIT_CLASS_TOOLS.has(tool)
}


/** Pick a lucide icon component for a known tool. Falls back to Wrench
 *  for unknown tools so rendering never crashes on a future tool name. */
export function getToolIcon(tool: string): LucideIcon {
  switch (tool) {
    case 'Read':
      return FileText
    case 'Edit':
    case 'MultiEdit':
    case 'NotebookEdit':
      return FileEdit
    case 'Write':
      return FilePlus
    case 'Bash':
      return Terminal
    case 'Grep':
    case 'Search':
      return Search
    case 'Glob':
    case 'LS':
      return FolderTree
    case 'WebFetch':
    case 'WebSearch':
      return Code2
    default:
      return Wrench
  }
}


/** Pick a per-tool one-liner summarising the tool's input. Each tool has
 *  its own most-meaningful field; falls back to the first scalar value
 *  for unknown tools. */
export function getToolInputSummary(
  tool: string,
  input: Record<string, unknown>,
): string {
  // Prefer the tool's known signature field.
  switch (tool) {
    case 'Read':
    case 'Edit':
    case 'MultiEdit':
    case 'Write':
    case 'NotebookEdit':
      return stringField(input, 'file_path') ?? firstScalar(input)
    case 'Bash':
      return stringField(input, 'command') ?? firstScalar(input)
    case 'Grep':
      return stringField(input, 'pattern') ?? firstScalar(input)
    case 'Glob':
      return stringField(input, 'pattern') ?? firstScalar(input)
    case 'LS':
      return stringField(input, 'path') ?? firstScalar(input)
    case 'WebFetch':
    case 'WebSearch':
      return stringField(input, 'url') ?? stringField(input, 'query') ?? firstScalar(input)
    default:
      return firstScalar(input)
  }
}


/** Pretty action verb for a tool — shown in the in-flight pill copy
 *  ("📖 Reading X" / "🛠 Editing X"). Falls back to the tool name. */
export function getToolActionVerb(tool: string): string {
  switch (tool) {
    case 'Read':
      return 'Reading'
    case 'Edit':
    case 'MultiEdit':
      return 'Editing'
    case 'Write':
      return 'Writing'
    case 'NotebookEdit':
      return 'Editing notebook'
    case 'Bash':
      return 'Running'
    case 'Grep':
    case 'Search':
      return 'Searching'
    case 'Glob':
      return 'Listing'
    case 'LS':
      return 'Listing'
    case 'WebFetch':
      return 'Fetching'
    case 'WebSearch':
      return 'Searching web'
    default:
      return tool
  }
}


// --------------------------------------------------------------------------- #
// Internal helpers                                                             #
// --------------------------------------------------------------------------- #


function stringField(input: Record<string, unknown>, key: string): string | null {
  const v = input[key]
  return typeof v === 'string' && v.length > 0 ? v : null
}


function firstScalar(input: Record<string, unknown>): string {
  for (const v of Object.values(input)) {
    if (typeof v === 'string' && v.length > 0) return v
    if (typeof v === 'number') return String(v)
  }
  return ''
}
