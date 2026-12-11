import { describe, expect, it } from 'vitest'
// `@git-diff-view/core` re-exports the highlighter of `@git-diff-view/lowlight` — the one every
// diff on the task page is coloured by, and the one `ui/patches/` narrows (ADR-122).
import { highlighter } from '@git-diff-view/core'

const registered = () => highlighter.getHighlighterEngine().listLanguages()

describe('the grammars the diff view highlights with', () => {
  it('covers the languages the analysed repositories are written in', () => {
    for (const lang of [
      'python', 'typescript', 'javascript', 'java', 'kotlin', 'c', 'cpp', 'csharp', 'go', 'rust',
      'ruby', 'php', 'swift', 'sql', 'bash', 'shell', 'yaml', 'json', 'xml', 'markdown', 'css',
      'scss', 'ini', 'makefile', 'diff',
    ]) {
      expect(highlighter.hasRegisteredCurrentLang(lang), lang).toBe(true)
    }
  })

  it('adds the nine the owner chose beyond the common set', () => {
    for (const lang of [
      '1c', 'dockerfile', 'gradle', 'groovy', 'nginx', 'powershell', 'properties', 'protobuf',
      'scala',
    ]) {
      expect(highlighter.hasRegisteredCurrentLang(lang), lang).toBe(true)
    }
  })

  it('does not carry all 192 grammars — the patch is applied', () => {
    // Red on an install that skipped `ui/patches/`: the library registers every grammar
    // highlight.js has, 929 kB of the diff chunk, and the build's chunk budget fails too.
    expect(registered().length).toBeLessThan(60)
    for (const lang of ['fortran', 'haskell', 'ocaml', 'erlang', 'vbscript']) {
      expect(highlighter.hasRegisteredCurrentLang(lang), lang).toBe(false)
    }
  })
})
