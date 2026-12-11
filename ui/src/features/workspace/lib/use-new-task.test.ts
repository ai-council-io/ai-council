import { describe, expect, it } from 'vitest'
import type { DeveloperVM, Project } from '@/types/api'
import { defaultModelFor } from './backend-models'
import { initialNewTaskForm, newTaskFormReducer } from './use-new-task'

const LOCAL = { id: 'p-l', provider: 'local', default_branch: 'main', current_branch: 'stable' } as unknown as Project
const FORGE = { id: 'p-f', provider: 'gitlab', default_branch: 'main', current_branch: null } as unknown as Project
const VM = { id: 'vm-1' } as unknown as DeveloperVM

describe('newTaskFormReducer', () => {
  it('starts on the initial project with its own branch', () => {
    expect(initialNewTaskForm(LOCAL)).toMatchObject({ project: LOCAL, vm: null, branch: 'stable' })
    expect(initialNewTaskForm(null)).toMatchObject({ project: null, branch: '' })
  })

  it('a project picked drops the VM and takes the new project’s branch', () => {
    const before = { ...initialNewTaskForm(FORGE), vm: VM, branch: 'feature/x', name: 'kept' }
    expect(newTaskFormReducer(before, { type: 'selectProject', project: LOCAL }))
      .toMatchObject({ project: LOCAL, vm: null, branch: 'stable', name: 'kept' })
    expect(newTaskFormReducer(before, { type: 'selectProject', project: null }))
      .toMatchObject({ project: null, vm: null, branch: '' })
  })

  it('a new backend starts on its headline model; the same one keeps the model picked', () => {
    const picked = { ...initialNewTaskForm(null), model: 'opus' }
    expect(newTaskFormReducer(picked, { type: 'setBackend', backend: 'claude-code' }).model).toBe('opus')
    expect(newTaskFormReducer(picked, { type: 'setBackend', backend: 'codex' }))
      .toMatchObject({ backend: 'codex', model: defaultModelFor('codex') })
  })

  it('reset forgets everything typed', () => {
    const typed = { ...initialNewTaskForm(FORGE), name: 'x', lint: 'ruff', createNewBranch: true, newBranchName: 'f' }
    expect(newTaskFormReducer(typed, { type: 'reset', project: null })).toEqual(initialNewTaskForm(null))
  })
})
