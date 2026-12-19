export function conventionHref(projectId: string, slug?: string): string {
  const base = `/projects/${projectId}/conventions`
  return slug ? `${base}/${encodeURIComponent(slug)}` : base
}
