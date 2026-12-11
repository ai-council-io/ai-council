import type { ProjectRepository } from '@/types/api'

/**
 * One-line description of a project's code: how many repositories it has and
 * which forges they live on. Shared by the dashboard project card and the
 * friendly-project row so a project reads the same wherever it is listed.
 *
 * `undefined` (a gateway response predating ADR-046) is not `[]`: the caller
 * must render nothing rather than assert the project has no code.
 */
export function describeRepositories(
  repositories: ProjectRepository[] | undefined,
): string | null {
  if (repositories === undefined) return null
  if (repositories.length === 0) return 'No code — knowledge & chat only'

  // `|| 'local'` covers rows written before the forge-identity migration, which
  // the type forbids but the database still holds.
  const providers = [...new Set(repositories.map((r) => r.provider || 'local'))]
  const noun = repositories.length === 1 ? 'repository' : 'repositories'
  return `${repositories.length} ${noun} · ${providers.join(' + ')}`
}
