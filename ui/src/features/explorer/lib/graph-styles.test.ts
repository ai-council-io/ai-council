import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'
import { FAMILY_COLORS, graphStyles, nodeColor, nodeFamily } from './graph-styles'

/**
 * The subjects come from the BACKEND's label registry, not from a list written
 * here. A test that restated the labels would be written by whoever forgot to
 * colour the new one, and would forget it identically — which is how every
 * TypeScript, PHP, C# and Java node came to share the default blue while this
 * file was green.
 */
const LABELS_PY = resolve(
  __dirname,
  '../../../../../packages/shared/src/ai_council_shared/graph_labels.py',
)

function labelsIn(constName: string): string[] {
  const source = readFileSync(LABELS_PY, 'utf-8')
  const block = new RegExp(`${constName}[^=]*=\\s*frozenset\\(\\{([^}]*)\\}\\)`).exec(source)
  if (!block) throw new Error(`${constName} not found in ${LABELS_PY}`)
  return [...block[1].matchAll(/"([^"]+)"/g)].map((m) => m[1])
}

describe('node colouring covers every label the backend can emit', () => {
  const packageLabels = labelsIn('PACKAGE_LABELS')
  const moduleLabels = labelsIn('MODULE_LABELS')

  it('reads the real registry', () => {
    // A gate over an empty list would pass on everything.
    expect(packageLabels).toContain('PythonPackage')
    expect(moduleLabels).toContain('TSModule')
    expect(packageLabels.length + moduleLabels.length).toBeGreaterThan(10)
  })

  it.each(packageLabels)('%s is a package', (label) => {
    expect(nodeFamily(label)).toBe('package')
  })

  it.each(moduleLabels)('%s is a module', (label) => {
    expect(nodeFamily(label)).toBe('module')
  })

  it('places the labels that have no language prefix', () => {
    expect(nodeFamily('Class')).toBe('class')
    expect(nodeFamily('Interface')).toBe('class')
    expect(nodeFamily('Function')).toBe('function')
    expect(nodeFamily('Repository')).toBe('structural')
    expect(nodeFamily('Directory')).toBe('structural')
  })

  it('admits a label it does not recognise instead of guessing (control)', () => {
    expect(nodeFamily('BoundedContext')).toBe('unknown')
    expect(nodeColor('BoundedContext')).toBe(FAMILY_COLORS.unknown)
  })

  it('gives every family a distinct valid colour', () => {
    const values = Object.values(FAMILY_COLORS)
    for (const color of values) expect(color).toMatch(/^#[0-9a-f]{6}$/i)
    expect(new Set(values).size).toBe(values.length)
  })
})

describe('graphStyles', () => {
  it('has node and edge selectors', () => {
    const selectors = graphStyles.map((s) => s.selector)
    expect(selectors).toContain('node')
    expect(selectors).toContain('edge')
    expect(selectors).toContain('node:selected')
    expect(selectors).toContain('edge:selected')
  })

  it('marks the entity the view is centred on', () => {
    expect(graphStyles.map((s) => s.selector)).toContain('node.focus-node')
  })

  it('has css properties for nodes', () => {
    const nodeStyle = graphStyles.find((s) => s.selector === 'node')
    expect(nodeStyle).toBeDefined()
    expect(nodeStyle!.css).toHaveProperty('background-color')
    expect(nodeStyle!.css).toHaveProperty('shape')
  })
})
