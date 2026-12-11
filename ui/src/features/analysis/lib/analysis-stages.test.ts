import { describe, expect, it } from 'vitest'
import {
  ALL_STAGES,
  ANALYSIS_PHASES,
  describeRun,
  NO_STAGE_MARKERS,
  readStages,
  stageOf,
} from './analysis-stages'

const keys = ALL_STAGES.map((s) => s.key)
const stateOf = (states: ReturnType<typeof readStages>, key: string) => states[keys.indexOf(key)]

describe('the stage table', () => {
  it('lists every stage once, in the order a run reports them', () => {
    expect(new Set(keys).size).toBe(keys.length)
    // The runner runs L6 BEFORE L5 (per-language layers first, then the architecture ones).
    // The page used to draw L5 first, so L5 read as done before it had started.
    expect(keys.indexOf('L6')).toBeLessThan(keys.indexOf('L5'))
    expect(keys.indexOf('analyzing')).toBeLessThan(keys.indexOf('L1'))
    expect(keys.indexOf('L10')).toBeLessThan(keys.indexOf('linking'))
    expect(keys.indexOf('findings')).toBeLessThan(keys.indexOf('vectorizing'))
    expect(keys.at(-1)).toBe('vectorizing')
  })

  it('gives the steps the page could not name before a place of their own', () => {
    // The longest stretch of a large run (38 of 49 minutes on keycloak) lit nothing.
    for (const key of ['parsing', 'analyzing', 'GitCoupling', 'linking', 'vectorizing']) {
      expect(stageOf(key), key).toBeDefined()
    }
  })

  it('flattens the phases without losing or reordering a stage', () => {
    expect(ANALYSIS_PHASES.flatMap((p) => p.stages)).toEqual(ALL_STAGES)
  })
})

describe('readStages', () => {
  it('lights the stage the run is on, marks the ones before it done and the rest pending', () => {
    const states = readStages('RUNNING', 'vectorizing')
    expect(stateOf(states, 'vectorizing')).toBe('running')
    expect(stateOf(states, 'findings')).toBe('done')
    expect(stateOf(states, 'L10')).toBe('done')
    expect(states.filter((s) => s === 'running')).toHaveLength(1)
  })

  it('does not mark a later layer done because the page lists it first', () => {
    const states = readStages('RUNNING', 'L6')
    expect(stateOf(states, 'L6')).toBe('running')
    expect(stateOf(states, 'L5')).toBe('pending')
    expect(stateOf(states, 'Data')).toBe('done')
  })

  it('names nothing when the run has not reported a stage yet', () => {
    expect(new Set(readStages('PENDING', null))).toEqual(new Set(['pending']))
    expect(new Set(readStages('RUNNING', ''))).toEqual(new Set(['pending']))
  })

  it('claims nothing about a value it has no stage for', () => {
    // A row an older version wrote. Lighting a guess would be the lie this table exists to end.
    const states = readStages('RUNNING', 'storing_vectors')
    expect(states).not.toContain('running')
    expect(states).not.toContain('done')
  })

  it('marks where a failed run stopped, and what it never reached', () => {
    const states = readStages('FAILED', 'L3')
    expect(stateOf(states, 'L2')).toBe('done')
    expect(stateOf(states, 'L3')).toBe('failed')
    expect(stateOf(states, 'Data')).toBe('not-reached')
    expect(stateOf(states, 'vectorizing')).toBe('not-reached')
  })

  it('marks where a cancelled run stopped without calling it a failure', () => {
    const states = readStages('CANCELLED', 'cloning')
    expect(stateOf(states, 'cloning')).toBe('stopped')
    expect(stateOf(states, 'parsing')).toBe('not-reached')
    expect(states).not.toContain('failed')
  })

  it('claims neither progress nor its absence when a stopped run named no stage', () => {
    // Every row stopped before 2026-09-30 lost its stage when it ended. Such a run may have
    // gone on for hours (one of keycloak's was reaped after ten), so "not reached" would be as
    // false as "done".
    expect(new Set(readStages('FAILED', null))).toEqual(new Set(['unknown']))
    expect(new Set(readStages('CANCELLED', ''))).toEqual(new Set(['unknown']))
  })

  it('shows a finished run done end to end', () => {
    // state-service clears the stage when a run completes, so this is what a finished row carries.
    expect(new Set(readStages('COMPLETED', null))).toEqual(new Set(['done']))
  })

  it('shows a run that had nothing to analyze as skipped, not done', () => {
    expect(new Set(readStages('COMPLETED', 'no_repositories'))).toEqual(new Set(['skipped']))
  })
})

describe('describeRun', () => {
  const run = (over: Partial<Parameters<typeof describeRun>[0]>) =>
    describeRun({ status: 'RUNNING', currentLayer: null, errorMessage: null, ...over })

  it('says what the run is doing, in words, while it runs', () => {
    const now = run({ currentLayer: 'vectorizing' })
    expect(now.tone).toBe('running')
    expect(now.headline).toBe('Building the search index')
    expect(now.detail).toMatch(/longest step/)
  })

  it('shows a value it cannot name as what it is, rather than hiding it', () => {
    const now = run({ currentLayer: 'storing_vectors' })
    expect(now.tone).toBe('running')
    expect(now.headline).toBe('Working: storing vectors')
  })

  it('says a queued run is waiting for the one before it', () => {
    const queued = run({ status: 'PENDING' })
    expect(queued.headline).toBe('Waiting in the queue')
    expect(queued.detail).toMatch(/one at a time/)
    expect(run({ status: 'RUNNING', currentLayer: '' }).headline).toBe('Waiting in the queue')
  })

  it('says the run is starting once the queue has handed it over', () => {
    // `starting` is what the analysis queue writes before the run reports its first stage.
    const starting = run({ currentLayer: 'starting' })
    expect(starting.tone).toBe('running')
    expect(starting.headline).toBe(NO_STAGE_MARKERS.starting.headline)
    expect(new Set(readStages('RUNNING', 'starting'))).toEqual(new Set(['pending']))
  })

  it('names where a failed run stopped', () => {
    const failed = run({ status: 'FAILED', currentLayer: 'parsing', errorMessage: 'Parse error' })
    expect(failed.tone).toBe('failed')
    expect(failed.headline).toBe('Analysis failed')
    expect(failed.detail).toBe('It stopped while parsing the source files.')
  })

  it('says so when a failed run did not record where it stopped', () => {
    const failed = run({ status: 'FAILED', currentLayer: null, errorMessage: 'workflow timed out' })
    expect(failed.detail).toBe('The run did not record the stage it stopped at.')
  })

  it('keeps the green headline for a completed run that lost nothing', () => {
    const done = run({ status: 'COMPLETED' })
    expect(done.tone).toBe('success')
    expect(done.headline).toBe('Analysis completed successfully')
  })

  it('turns amber when a completed run carries what it lost', () => {
    const partial = run({ status: 'COMPLETED', errorMessage: 'SonarQube scan failed' })
    expect(partial.tone).toBe('warning')
    expect(partial.headline).toBe('This run is incomplete')
  })

  it('says why a run with no repositories did nothing', () => {
    const empty = run({ status: 'COMPLETED', currentLayer: 'no_repositories' })
    expect(empty.headline).toBe(NO_STAGE_MARKERS.no_repositories.headline)
    expect(empty.tone).toBe('neutral')
  })

  it('names where a cancelled run stopped', () => {
    const cancelled = run({ status: 'CANCELLED', currentLayer: 'L8' })
    expect(cancelled.headline).toBe('Analysis cancelled')
    expect(cancelled.detail).toBe('It stopped while looking for smells (L8).')
  })
})
