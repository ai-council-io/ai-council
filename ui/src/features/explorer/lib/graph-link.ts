import { nodeFamily } from './graph-styles'

/**
 * One place that knows how to ask for the graph around an entity.
 *
 * Before AF-245 every screen that linked here hand-wrote the URL, and that is
 * how the parameter came to be dropped for as long as it was: the address was
 * right in two files and understood in none. A single builder means the next
 * screen that wants this inherits the whole shape, including the level.
 */

export const GRAPH_LEVELS = ['package', 'module', 'class', 'function'] as const
export type GraphLevel = (typeof GRAPH_LEVELS)[number]

/**
 * Which level answers "what is around THIS?" for an entity of this type.
 *
 * Asking for a function's neighbourhood at package level is not wrong so much
 * as useless: the walk follows DEPENDS_ON between packages, finds nothing that
 * touches the function, and the screen honestly reports an entity with no
 * connections. The entity had connections; the question was aimed one storey up.
 *
 * The families come from `nodeFamily`, which reads the backend's own label
 * registry, so a language added later lands correctly without this file
 * changing.
 */
export function graphLevelFor(nodeType: string): GraphLevel {
  const family = nodeFamily(nodeType)
  if (family === 'module' || family === 'class' || family === 'function' || family === 'package') {
    return family
  }
  // Repositories, directories and anything unrecognised: the widest view is the
  // honest default — it shows the most and claims the least.
  return 'package'
}

/** The address of the graph centred on one entity. */
export function graphHref(projectId: string, fqn: string, nodeType?: string): string {
  const level = graphLevelFor(nodeType ?? '')
  return `/projects/${projectId}/graph?start_fqn=${encodeURIComponent(fqn)}&level=${level}`
}
