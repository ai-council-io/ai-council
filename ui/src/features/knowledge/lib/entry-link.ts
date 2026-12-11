/**
 * The address of one knowledge entry: `/projects/<id>/knowledge/<type>/<id>` (ADR-203).
 *
 * An entry's identity in the graph is `<project>::knowledge/<type>/<id>`. The project is already
 * in the route, so repeating it inside the address buys nothing — and it forces `::` and `/` to be
 * percent-encoded. `%3A%3A` and `%2F` in a URL are long, unreadable, and hazardous: an encoded
 * slash is refused or normalised differently by servers and proxies. The two parts a reader
 * actually needs are both URL-safe, so the address is a clean path and nothing is encoded.
 *
 * `ENTRY_PARAM` remains only to READ the old `?entry=<fqn>` form and redirect it to the path;
 * nothing new produces it. (The knowledge-review page has an `entry` query parameter of its own —
 * it narrows that page's journal — and this module does not speak about it.)
 */
export const ENTRY_PARAM = 'entry'

export interface EntryAddressParts {
  type: string
  id: string
}

/**
 * `<project>::knowledge/<type>/<id>` → its two path parts, or `null` for any other address.
 * A bare `knowledge/<type>/<id>` (no project prefix) is accepted too: the page displays and the
 * journal prints addresses both ways.
 */
export function splitEntryAddress(
  projectId: string | undefined,
  fqn: string,
): EntryAddressParts | null {
  const prefix = projectId ? `${projectId}::` : ''
  const rest = fqn.startsWith(prefix) ? fqn.slice(prefix.length) : fqn
  const marker = 'knowledge/'
  if (!rest.startsWith(marker)) return null
  const tail = rest.slice(marker.length)
  const slash = tail.indexOf('/')
  if (slash <= 0 || slash === tail.length - 1) return null
  const type = tail.slice(0, slash)
  const id = tail.slice(slash + 1)
  return id.includes('/') ? null : { type, id }
}

/**
 * One part of an entry's path. `@` stays as it is: a text of an entry has an address of its own, `<id>@<n>` for
 * a branch's revision and `<id>@head` for the entry's own text (ADR-233), and `@` is legal in a path segment —
 * `%40` would only make a shared link harder to read.
 */
function pathSegment(part: string): string {
  return encodeURIComponent(part).replaceAll('%40', '@')
}

/** The graph address a route names: `<project>::knowledge/<type>/<id>`. */
export function entryAddress(
  projectId: string | undefined,
  type: string,
  id: string,
): string {
  return `${projectId}::knowledge/${type}/${id}`
}

/** The page's own address with no entry open: the list. Every entry address starts with it. */
export function knowledgeListHref(projectId: string | undefined): string {
  return `/projects/${projectId}/knowledge`
}

/**
 * Where a link to this entry goes: the clean path for an entry address, the old query form for
 * anything else (kept so a link to a non-entry address still opens the page and names its refusal
 * instead of pointing at a route that cannot spell it).
 */
export function entryHref(projectId: string | undefined, fqn: string): string {
  const base = knowledgeListHref(projectId)
  const parts = splitEntryAddress(projectId, fqn)
  if (!parts) return `${base}?${ENTRY_PARAM}=${encodeURIComponent(fqn)}`
  return `${base}/${pathSegment(parts.type)}/${pathSegment(parts.id)}`
}

/**
 * Where opening `fqn` — or closing the open entry, for `null` — takes the page, keeping the
 * address's other parameters. An address the path cannot spell keeps the old query form: the
 * page reads it, and the server answers the refusal by name.
 */
export function selectionHref(
  projectId: string | undefined,
  fqn: string | null,
  current: URLSearchParams,
): string {
  const base = knowledgeListHref(projectId)
  const next = new URLSearchParams(current)
  next.delete(ENTRY_PARAM)
  const query = next.toString()
  const withQuery = (path: string) => (query ? `${path}?${query}` : path)
  if (!fqn) return withQuery(base)
  const parts = splitEntryAddress(projectId, fqn)
  if (!parts) {
    next.set(ENTRY_PARAM, fqn)
    return `${base}?${next.toString()}`
  }
  return withQuery(`${base}/${pathSegment(parts.type)}/${pathSegment(parts.id)}`)
}

/**
 * Where an address that should not stay is sent: an old `?entry=<fqn>` link to the entry's own
 * path (other parameters kept), and a type without an id — which names no entry — to the list.
 * `null` when the address stands.
 */
export function redirectFor(
  projectId: string | undefined,
  entryType: string | undefined,
  entryId: string | undefined,
  current: URLSearchParams,
): string | null {
  const legacy = current.get(ENTRY_PARAM)
  if (legacy && splitEntryAddress(projectId, legacy)) return selectionHref(projectId, legacy, current)
  if (entryType && !entryId) return knowledgeListHref(projectId)
  return null
}
