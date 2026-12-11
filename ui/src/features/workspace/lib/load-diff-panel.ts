/**
 * The one import of the diff renderer.
 *
 * `LazyDiffPanel` renders through it, and the Files pane calls it the moment it becomes
 * active, so the renderer downloads alongside the diff's own request instead of after it.
 * Both go through this function, so both share one chunk and one download.
 */
export function loadDiffPanel() {
  return import('../components/DiffPanel')
}
