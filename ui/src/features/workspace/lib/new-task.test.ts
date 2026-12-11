import { describe, expect, it } from 'vitest'
import type { DeveloperVM, Project } from '@/types/api'
import {
  branchReadiness, buildCreateTaskRequest, forgeProviderOf, forgeReady, projectBranch, reachedSections, snapBase,
  startedDescription, stepStates, suggestStatus, taskPreview, type NewTaskFields,
} from './new-task'

const LOCAL = { id: 'p-l', name: 'local', provider: 'local', default_branch: 'main', current_branch: 'stable' } as unknown as Project
const FORGE = { id: 'p-f', name: 'forge', provider: 'gitlab', default_branch: 'main', current_branch: null, canonical_url: 'https://g/x' } as unknown as Project
const VM = { id: 'vm-1', name: 'mini' } as unknown as DeveloperVM

const FIELDS: NewTaskFields = {
  name: '', backend: 'claude-code', model: 'sonnet',
  tokenLimits: { input_tokens: '', output_tokens: '', cache_read_tokens: '', cache_creation_tokens: '' },
  lint: '', test: '', runTests: false,
}

describe('projectBranch', () => {
  it('offers a local project only its live HEAD', () => {
    expect(projectBranch(LOCAL)).toBe('stable')
    expect(projectBranch({ ...LOCAL, current_branch: null } as Project)).toBeNull()
  })

  it('falls back to the default branch for a forge project', () => {
    expect(projectBranch(FORGE)).toBe('main')
    expect(projectBranch({ ...FORGE, current_branch: 'dev' } as Project)).toBe('dev')
  })

  it('reads a project with no provider as local', () => {
    expect(projectBranch({ ...LOCAL, provider: undefined, current_branch: null } as unknown as Project)).toBeNull()
  })
})

describe('forgeProviderOf', () => {
  it('names the forge, and nothing for a local project or none', () => {
    expect(forgeProviderOf(FORGE)).toBe('gitlab')
    expect(forgeProviderOf(LOCAL)).toBeNull()
    expect(forgeProviderOf(null)).toBeNull()
  })
})

describe('snapBase', () => {
  it('keeps a base that is listed, and anything while nothing is listed', () => {
    expect(snapBase('dev', ['main', 'dev'], 'main')).toBeNull()
    expect(snapBase('gone', [], 'main')).toBeNull()
  })

  it('moves a missing base to the default branch when listed, else to the first', () => {
    expect(snapBase('gone', ['dev', 'main'], 'main')).toBe('main')
    expect(snapBase('gone', ['dev', 'main'], 'trunk')).toBe('dev')
    expect(snapBase('gone', ['dev', 'main'], null)).toBe('dev')
  })
})

describe('branchReadiness', () => {
  it('needs only a base when working on an existing branch', () => {
    expect(branchReadiness({ branch: ' main ', createNewBranch: false, newBranchName: 'x y' }))
      .toMatchObject({ ready: true, workBranch: 'main', base: 'main' })
    expect(branchReadiness({ branch: '  ', createNewBranch: false, newBranchName: '' }).ready).toBe(false)
  })

  it('needs a base and a distinct new name without spaces in new-branch mode', () => {
    const ready = (branch: string, newBranchName: string) =>
      branchReadiness({ branch, createNewBranch: true, newBranchName })
    expect(ready('main', ' feature/x ')).toMatchObject({ ready: true, workBranch: 'feature/x', problem: null })
    expect(ready('main', '')).toMatchObject({ ready: false, problem: null })
    expect(ready('', 'feature/x')).toMatchObject({ ready: false, problem: null })
    expect(ready('main', 'main')).toMatchObject({ ready: false, problem: 'same-as-base' })
    expect(ready('main', 'my branch')).toMatchObject({ ready: false, problem: 'spaces' })
  })
})

describe('stepStates', () => {
  it('opens each step once the one before it is done', () => {
    expect(stepStates(null, null, false)).toEqual({ project: 'active', vm: 'pending', branch: 'pending', backend: 'pending' })
    expect(stepStates(FORGE, null, false)).toEqual({ project: 'done', vm: 'active', branch: 'pending', backend: 'pending' })
    expect(stepStates(FORGE, VM, false)).toEqual({ project: 'done', vm: 'done', branch: 'active', backend: 'pending' })
    expect(stepStates(FORGE, VM, true)).toEqual({ project: 'done', vm: 'done', branch: 'done', backend: 'active' })
  })
})

describe('forgeReady', () => {
  const gate = { forge: true, loading: false, connected: true, reauthRequired: false }
  it('never gates a local project, nor while the connections load', () => {
    expect(forgeReady({ ...gate, forge: false, connected: false })).toBe(true)
    expect(forgeReady({ ...gate, loading: true, connected: false })).toBe(true)
  })

  it('needs a connection whose token is alive', () => {
    expect(forgeReady(gate)).toBe(true)
    expect(forgeReady({ ...gate, connected: false })).toBe(false)
    expect(forgeReady({ ...gate, reauthRequired: true })).toBe(false)
  })
})

describe('the request, and what is read off it', () => {
  const newBranch = branchReadiness({ branch: 'main', createNewBranch: true, newBranchName: 'feature/x' })

  it('carries only what was set', () => {
    const request = buildCreateTaskRequest({ project: FORGE, vm: VM }, branchReadiness({ branch: 'main', createNewBranch: false, newBranchName: '' }), false, FIELDS)
    expect(request).toEqual({
      project_id: 'p-f', vm_id: 'vm-1', branch: 'main',
      backend_config: { provider: 'claude-code', model: 'sonnet' },
    })
  })

  it('carries the base, the name, the limits and the pre-commit override when set', () => {
    const request = buildCreateTaskRequest({ project: FORGE, vm: VM }, newBranch, true, {
      ...FIELDS, name: ' OAuth ', lint: ' ruff ', runTests: true,
      tokenLimits: { ...FIELDS.tokenLimits, output_tokens: '5000' },
    })
    expect(request).toMatchObject({
      branch: 'feature/x', base_branch: 'main', name: 'OAuth',
      backend_config: { token_caps: { output_tokens: 5000 }, precommit: { lint_command: 'ruff', run_tests: true } },
    })
  })

  it('names the base in the started line only for a new branch', () => {
    const request = buildCreateTaskRequest({ project: FORGE, vm: VM }, newBranch, true, FIELDS)
    expect(startedDescription(request)).toBe('claude-code · sonnet · feature/x (from main)')
    expect(startedDescription({ ...request, base_branch: undefined })).toBe('claude-code · sonnet · feature/x')
  })

  it('prints the preview from the request', () => {
    const request = buildCreateTaskRequest({ project: FORGE, vm: VM }, newBranch, true, { ...FIELDS, test: 'pytest' })
    expect(taskPreview(FORGE, VM, request)).toBe(`task "forge" {
  vm            = "mini"
  branch        = "feature/x"
  base_branch   = "main"
  backend       = "claude-code"
  model         = "sonnet"
  token_limits  = —
  lint          = "(project default)"
  test          = "pytest"
  run_tests     = false
  canonical_url = "https://g/x"
}`)
  })
})

describe('suggestStatus', () => {
  it('reads an unusable draft as an error', () => {
    expect(suggestStatus('idle', true)).toBe('idle')
    expect(suggestStatus('pending', false)).toBe('pending')
    expect(suggestStatus('error', false)).toBe('error')
    expect(suggestStatus('success', true)).toBe('error')
    expect(suggestStatus('success', false)).toBe('ready')
  })
})

describe('reachedSections', () => {
  const ready = { provider: 'gitlab' as const, ready: true }
  it('opens the VM step once a project is chosen and its forge is ready', () => {
    expect(reachedSections(null, null, ready)).toEqual({ forgeGate: false, vm: false, target: null })
    expect(reachedSections(FORGE, null, ready)).toEqual({ forgeGate: false, vm: true, target: null })
    expect(reachedSections(FORGE, VM, ready)).toEqual({ forgeGate: false, vm: true, target: { project: FORGE, vm: VM } })
  })

  it('puts the forge gate in place of every later step', () => {
    expect(reachedSections(FORGE, VM, { provider: 'gitlab', ready: false }))
      .toEqual({ forgeGate: true, vm: false, target: null })
    expect(reachedSections(LOCAL, VM, { provider: null, ready: true }).forgeGate).toBe(false)
  })
})
