/**
 * Guard: every password-type field says which password it is — `new-password` or
 * `current-password` — so the browser does not fill the Council sign-in into it.
 *
 * Measured 2026-10-22 in Chrome on Settings → Ticket Sources → Jira: a text field (the email) beside
 * a password field (the token) read to the browser as a sign-in form, and Chrome filled in the
 * operator's Council login — the address into Email, the PASSWORD into the token field. Autofill
 * fires input events, so the form's state held them, and Save would have stored the Council password
 * as a Jira token. Every field carried `autocomplete="off"`, which Chrome ignores on a password
 * field. The same shape stood in three more forms (a SonarQube token, a Google application secret, a
 * new user's password). This walks the source and fails on a password field that names neither.
 *
 * What it does not see: a field whose `type` is an expression, a tag that is not self-closing, or a
 * component that sets `type="password"` inside itself. It reads the source text, not the rendered tree.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const SRC = resolve(process.cwd(), 'src')
const NAMED = /autoComplete="(new-password|current-password)"/

function sourceFiles(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full))
    else if (entry.endsWith('.tsx') && !/\.test\.tsx$/.test(entry)) found.push(full)
  }
  return found
}

/** Each self-closing JSX tag that sets `type="password"`, as written. */
function passwordTags(source: string): string[] {
  const tags: string[] = []
  for (const match of source.matchAll(/type="password"/g)) {
    const start = source.lastIndexOf('<', match.index)
    const end = source.indexOf('/>', match.index)
    if (start >= 0 && end > 0) tags.push(source.slice(start, end + 2))
  }
  return tags
}

describe('a password field names which password it is', () => {
  const files = sourceFiles(SRC)

  it('finds the password fields at all (the control: the sign-in page has one)', () => {
    const login = files.find((f) => f.endsWith('features/auth/components/LoginPage.tsx'))
    expect(login).toBeDefined()
    expect(passwordTags(readFileSync(login as string, 'utf8'))).toHaveLength(1)
  })

  it('every one is new-password or current-password, never off or unsaid', () => {
    const unnamed = files.flatMap((file) =>
      passwordTags(readFileSync(file, 'utf8'))
        .filter((tag) => !NAMED.test(tag))
        .map((tag) => `${relative(SRC, file)}: ${tag.replace(/\s+/g, ' ').slice(0, 120)}`),
    )
    expect(unnamed).toEqual([])
  })
})
