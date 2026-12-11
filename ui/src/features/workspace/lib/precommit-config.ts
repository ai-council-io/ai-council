// --------------------------------------------------------------------------- #
// precommit-config — pure resolution of the effective pre-commit config for a #
// task (ADR-035, T8.2.d.2.c).                                                 #
//                                                                             #
// The lint/test COMMANDS resolve task-override-then-project-default; an empty #
// string counts as "absent" (a cleared field falls back, never blanks out a  #
// project default). `runTests` is a task-only toggle (tests are opt-in —     #
// slow; the linter is always available). The resolved commands are what the  #
// CommitBottomBar (T8.2.d.2.e) sends to the pre-commit engine (T8.2.d.2.d);  #
// the operator owns their VM, so resolution is client-side, no server read.  #
// --------------------------------------------------------------------------- #


import type { TaskBackendConfig, ProjectSettings } from '@/types/api'


export interface ResolvedPrecommit {
  /** Effective lint command, or '' when neither task nor project sets one. */
  lintCommand: string
  /** Effective test command, or '' when neither sets one. */
  testCommand: string
  /** Whether tests run in the pre-commit check (task-only, default false). */
  runTests: boolean
}


type PrecommitSection = TaskBackendConfig['precommit']
type ProjectPrecommit = NonNullable<ProjectSettings['precommit']>


/** task-override-then-project-default, treating empty/whitespace as absent. */
function pick(taskValue: string | undefined, projectValue: string | undefined): string {
  const t = (taskValue ?? '').trim()
  if (t) return t
  return (projectValue ?? '').trim()
}


/**
 * Resolve the effective pre-commit config from a task's backend_config
 * override and the project's settings default.
 */
export function resolvePrecommitConfig(
  taskPrecommit: PrecommitSection | undefined,
  projectPrecommit: ProjectPrecommit | undefined,
): ResolvedPrecommit {
  return {
    lintCommand: pick(taskPrecommit?.lint_command, projectPrecommit?.lint_command),
    testCommand: pick(taskPrecommit?.test_command, projectPrecommit?.test_command),
    // Tests are opt-in per task — no project-level default; missing = off.
    runTests: taskPrecommit?.run_tests === true,
  }
}


/**
 * Build the single shell command the pre-commit check runs (T8.2.d.2.e).
 *
 * Combines the (always-on) lint command with the test command (only when the
 * task opted in via ``runTests``), joined with ``&&`` so the linter gates the
 * test run — the natural pre-commit order. Each guard from the T8.2.d.2.c
 * review is honoured: an empty resolved command is skipped, and tests run only
 * when ``runTests && testCommand``. Returns ``''`` when nothing is configured
 * (the UI then hides the "Run check" affordance).
 */
export function buildCheckCommand(resolved: ResolvedPrecommit): string {
  const parts: string[] = []
  if (resolved.lintCommand) parts.push(resolved.lintCommand)
  if (resolved.runTests && resolved.testCommand) parts.push(resolved.testCommand)
  return parts.join(' && ')
}


/**
 * The task's own override section, written by the New Task dialog: only the commands typed and an
 * enabled tests toggle. Null when nothing was customised, so the task carries no `precommit` key
 * and inherits the project's defaults as `resolvePrecommitConfig` reads them.
 */
export function precommitOverride(lint: string, test: string, runTests: boolean): PrecommitSection | null {
  const section: NonNullable<PrecommitSection> = {}
  if (lint.trim()) section.lint_command = lint.trim()
  if (test.trim()) section.test_command = test.trim()
  if (runTests) section.run_tests = true
  return Object.keys(section).length > 0 ? section : null
}
