import { describe, expect, it } from 'vitest'
import {
  Code2,
  FileEdit,
  FilePlus,
  FileText,
  FolderTree,
  Search,
  Terminal,
  Wrench,
} from 'lucide-react'
import {
  getToolActionVerb,
  getToolIcon,
  getToolInputSummary,
  isEditClassTool,
} from './tool-presentation'


describe('isEditClassTool', () => {
  it('matches Edit / MultiEdit / Write / NotebookEdit', () => {
    expect(isEditClassTool('Edit')).toBe(true)
    expect(isEditClassTool('MultiEdit')).toBe(true)
    expect(isEditClassTool('Write')).toBe(true)
    expect(isEditClassTool('NotebookEdit')).toBe(true)
  })

  it('does not match read-only tools', () => {
    expect(isEditClassTool('Read')).toBe(false)
    expect(isEditClassTool('Bash')).toBe(false)
    expect(isEditClassTool('Grep')).toBe(false)
    expect(isEditClassTool('Unknown')).toBe(false)
  })
})


describe('getToolIcon', () => {
  it('picks per-tool icon for known tools', () => {
    expect(getToolIcon('Read')).toBe(FileText)
    expect(getToolIcon('Edit')).toBe(FileEdit)
    expect(getToolIcon('MultiEdit')).toBe(FileEdit)
    expect(getToolIcon('Write')).toBe(FilePlus)
    expect(getToolIcon('Bash')).toBe(Terminal)
    expect(getToolIcon('Grep')).toBe(Search)
    expect(getToolIcon('Glob')).toBe(FolderTree)
    expect(getToolIcon('WebFetch')).toBe(Code2)
  })

  it('falls back to Wrench for unknown tools', () => {
    expect(getToolIcon('FutureTool')).toBe(Wrench)
    expect(getToolIcon('')).toBe(Wrench)
  })
})


describe('getToolInputSummary', () => {
  it('Read picks file_path', () => {
    expect(getToolInputSummary('Read', { file_path: '/a/b.py' })).toBe('/a/b.py')
  })

  it('Edit picks file_path', () => {
    expect(getToolInputSummary('Edit', { file_path: '/a/b.py' })).toBe('/a/b.py')
  })

  it('Bash picks command', () => {
    expect(getToolInputSummary('Bash', { command: 'ls -la' })).toBe('ls -la')
  })

  it('Grep picks pattern', () => {
    expect(getToolInputSummary('Grep', { pattern: 'foo.*bar' })).toBe('foo.*bar')
  })

  it('WebFetch picks url over query when both present', () => {
    expect(
      getToolInputSummary('WebFetch', { url: 'https://x.com', query: 'q' }),
    ).toBe('https://x.com')
  })

  it('falls back to first scalar for unknown tool', () => {
    expect(
      getToolInputSummary('UnknownTool', { foo: 'bar' }),
    ).toBe('bar')
  })

  it('returns empty string when no usable field present', () => {
    expect(getToolInputSummary('Read', {})).toBe('')
    expect(getToolInputSummary('Read', { file_path: '' })).toBe('')
  })

  it('preferred field present but empty falls back to first scalar', () => {
    expect(
      getToolInputSummary('Read', { file_path: '', backup: 'x' }),
    ).toBe('x')
  })
})


describe('getToolActionVerb', () => {
  it('per-tool verbs', () => {
    expect(getToolActionVerb('Read')).toBe('Reading')
    expect(getToolActionVerb('Edit')).toBe('Editing')
    expect(getToolActionVerb('Write')).toBe('Writing')
    expect(getToolActionVerb('Bash')).toBe('Running')
    expect(getToolActionVerb('Grep')).toBe('Searching')
    expect(getToolActionVerb('WebFetch')).toBe('Fetching')
  })

  it('falls back to tool name for unknown tools', () => {
    expect(getToolActionVerb('FutureTool')).toBe('FutureTool')
  })
})
