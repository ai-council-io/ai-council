/**
 * Turning an FQN into something a person recognises.
 *
 * Both helpers used to live in the component that rendered them, exported so
 * their tests could reach them. A `.tsx` that exports anything besides
 * components loses Fast Refresh for the whole file — every edit becomes a full
 * remount — which is what `react-refresh/only-export-components` was telling
 * us. Pure string work belongs next to the other explorer lib helpers anyway.
 */

/** The suffix that tells an overload (`getPet@6a453e6b`) or a PHP global
 *  declaration (`Popup_Picker@1a2b3c4d`) from others of its name — the same
 *  form as `ai_council_shared.fqn.without_entity_suffix`. */
const ENTITY_SUFFIX = /@[0-9a-f]{8}$/

/** The tail of an FQN is what a person recognises when the graph has not
 *  loaded yet — better than showing them the whole identifier. */
export function labelFromFqn(fqn: string): string {
  // FQNs come in two shapes and the naive "last dotted segment" mangles one of
  // them: `file/ai-council/ui/src/app/router.tsx` would read as "tsx". Drop the
  // type prefix, then let the remainder say which shape it is.
  const afterType = fqn.includes('/') ? fqn.slice(fqn.indexOf('/') + 1) : fqn
  if (afterType.includes('/')) return afterType.slice(afterType.lastIndexOf('/') + 1)
  const tail = afterType.split('.').pop() || afterType
  return tail.replace(ENTITY_SUFFIX, '')
}

/** The part of an FQN a reader recognises: everything after the type prefix. */
export function shortFqn(fqn: string): string {
  const afterProject = fqn.includes('::') ? fqn.slice(fqn.indexOf('::') + 2) : fqn
  return afterProject.includes('/')
    ? afterProject.slice(afterProject.indexOf('/') + 1)
    : afterProject
}
