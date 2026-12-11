import type cytoscape from 'cytoscape'
import { MODULE_LABELS, PACKAGE_LABELS } from '@/lib/graph-labels'

/**
 * Node colour is derived from the label's FAMILY, never from a colour per label.
 *
 * The graph is polyglot: `node_type` carries the concrete Neo4j label, and the
 * backend registers a new one per language (`PythonPackage`, `TSPackage`,
 * `PHPNamespace`, `JavaFile`, `RustModule`, …) in
 * `packages/shared/src/ai_council_shared/graph_labels.py`. A four-entry colour
 * map — which is what this file held — painted every TypeScript, PHP, C# and
 * Java node the same default blue.
 *
 * The package and module families are the backend's own lists (`@/lib/graph-labels`,
 * held equal to the registry by its test) — Rust's `RustModule` is a package, so the
 * word a label ends in does not decide it. Labels outside those lists (`File`,
 * `Interface`, …) are placed by the word they end in, and `graph-styles.test.ts`
 * reads the real registry to prove every registered label lands in its family.
 */
export const FAMILY_COLORS = {
  package: '#3b82f6',
  module: '#8b5cf6',
  class: '#f59e0b',
  function: '#10b981',
  /** Repositories, directories, plain files — scaffolding, deliberately muted. */
  structural: '#64748b',
  /** A label no family claims. Neutral on purpose: an unknown type must not
   *  borrow the authority of a known one. */
  unknown: '#a1a1aa',
} as const

export type NodeFamily = keyof typeof FAMILY_COLORS

const PACKAGES = new Set(PACKAGE_LABELS)
const MODULES = new Set(MODULE_LABELS)

export function nodeFamily(nodeType: string): NodeFamily {
  if (PACKAGES.has(nodeType)) return 'package'
  if (MODULES.has(nodeType)) return 'module'
  if (/(?:Package|Namespace)$/.test(nodeType)) return 'package'
  if (/(?:Module|File)$/.test(nodeType)) return 'module'
  if (/(?:Class|Interface|Trait|Enum|Struct)$/.test(nodeType)) return 'class'
  if (/(?:Function|Method)$/.test(nodeType)) return 'function'
  if (nodeType === 'Repository' || nodeType === 'Directory') return 'structural'
  return 'unknown'
}

export function nodeColor(nodeType: string): string {
  return FAMILY_COLORS[nodeFamily(nodeType)]
}

/** Legend rows, in the order a reader walks the hierarchy. */
export const FAMILY_LEGEND: { family: NodeFamily; label: string }[] = [
  { family: 'package', label: 'Package' },
  { family: 'module', label: 'Module' },
  { family: 'class', label: 'Class' },
  { family: 'function', label: 'Function' },
]

// Use CSS-based stylesheets for flexibility
export const graphStyles: cytoscape.StylesheetCSS[] = [
  {
    selector: 'node',
    css: {
      label: 'data(label)' as string,
      'text-valign': 'center',
      'text-halign': 'center',
      'font-size': 11,
      // Below this effective size a label is not small, it is noise: at the
      // zoom a 59-node neighbourhood fits into, every node wore an unreadable
      // smudge. Hiding them leaves the SHAPE legible, which is what a zoomed-out
      // graph is for; the labels come back as the reader zooms in.
      'min-zoomed-font-size': 7,
      // The node itself is the background, so light text with a dark outline
      // reads on either theme without the stylesheet knowing which is active.
      color: '#f4f4f5',
      'text-outline-color': '#18181b',
      'text-outline-width': 1,
      'background-color': 'data(nodeColor)' as string,
      shape: 'roundrectangle',
      width: 'label' as unknown as number,
      height: 30,
      padding: '12px',
      'border-width': 1,
      'border-color': 'data(nodeColor)' as string,
    },
  },
  {
    // The entity the view is centred on. Without a mark, "the neighbourhood of
    // X" and "some graph" look identical, and the question the user asked
    // disappears into the answer.
    selector: 'node.focus-node',
    css: {
      'border-width': 4,
      'border-color': '#fafafa',
      'font-size': 13,
      'z-index': 10,
    },
  },
  {
    selector: 'node:selected',
    css: {
      'border-color': '#93c5fd',
      'border-width': 3,
    },
  },
  {
    selector: 'node:active',
    css: {
      'overlay-opacity': 0.1,
    },
  },
  {
    selector: 'edge',
    css: {
      width: 1.5,
      'line-color': '#71717a',
      'target-arrow-color': '#71717a',
      'target-arrow-shape': 'triangle',
      'curve-style': 'bezier',
      'arrow-scale': 0.8,
    },
  },
  {
    selector: 'edge:selected',
    css: {
      'line-color': '#3b82f6',
      'target-arrow-color': '#3b82f6',
      width: 2.5,
    },
  },
]
