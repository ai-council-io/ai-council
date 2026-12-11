import { describe, expect, it } from 'vitest'
import type { FileNode } from '../types/file-tree'
import { buildFileTree } from './build-file-tree'


function f(path: string, status: FileNode['status'] = 'unchanged', linesAdded?: number, linesRemoved?: number): FileNode {
  return { path, status, linesAdded, linesRemoved }
}


describe('buildFileTree', () => {
  it('returns empty array for empty input', () => {
    expect(buildFileTree([])).toEqual([])
  })

  it('renders flat files as siblings at root', () => {
    const result = buildFileTree([f('a.txt'), f('b.txt')])
    expect(result).toHaveLength(2)
    expect(result.every((n) => n.kind === 'file')).toBe(true)
  })

  it('groups nested paths into folders', () => {
    const result = buildFileTree([f('src/a.ts'), f('src/b.ts')])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('folder')
    if (result[0]?.kind === 'folder') {
      expect(result[0].name).toBe('src')
      expect(result[0].children.map((c) => c.name)).toEqual(['a.ts', 'b.ts'])
    }
  })

  it('handles deep nesting (3+ levels)', () => {
    const result = buildFileTree([f('a/b/c/d.ts')])
    expect(result).toHaveLength(1)
    if (result[0]?.kind === 'folder') {
      expect(result[0].name).toBe('a')
      const b = result[0].children[0]
      if (b?.kind === 'folder') {
        const c = b.children[0]
        if (c?.kind === 'folder') {
          expect(c.children[0]?.name).toBe('d.ts')
        }
      }
    }
  })

  it('sorts paths alphabetically across siblings', () => {
    const result = buildFileTree([f('c.txt'), f('a.txt'), f('b.txt')])
    expect(result.map((n) => n.name)).toEqual(['a.txt', 'b.txt', 'c.txt'])
  })

  it('aggregates folder status to worst descendant', () => {
    const result = buildFileTree([
      f('src/a.ts', 'unchanged'),
      f('src/b.ts', 'untracked'),
      f('src/c.ts', 'modified'),
    ])
    if (result[0]?.kind === 'folder') {
      // modified has the highest precedence.
      expect(result[0].status).toBe('modified')
    }
  })

  it('aggregates line counts bottom-up', () => {
    const result = buildFileTree([
      f('src/a.ts', 'modified', 10, 4),
      f('src/b.ts', 'modified', 5, 2),
    ])
    if (result[0]?.kind === 'folder') {
      expect(result[0].linesAdded).toBe(15)
      expect(result[0].linesRemoved).toBe(6)
    }
  })

  it('mixed root-level files and folders', () => {
    const result = buildFileTree([f('README.md'), f('src/a.ts')])
    expect(result.map((n) => n.kind)).toEqual(['file', 'folder'])
    expect(result.map((n) => n.name)).toEqual(['README.md', 'src'])
  })

  it('two paths sharing prefix collapse into shared folder', () => {
    const result = buildFileTree([
      f('src/foo/a.ts'),
      f('src/foo/b.ts'),
      f('src/bar/c.ts'),
    ])
    if (result[0]?.kind === 'folder') {
      // src has two folder children: bar (alpha sort first) + foo
      expect(result[0].children.map((c) => c.name)).toEqual(['bar', 'foo'])
    }
  })
})
