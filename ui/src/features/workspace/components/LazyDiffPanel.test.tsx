import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('./DiffPanel', () => ({
  DiffPanel: (props: { data?: { newFile?: { fileName?: string } }; forceUnified?: boolean }) => (
    <div
      data-testid="diff-panel-stub"
      data-filename={props.data?.newFile?.fileName ?? ''}
      data-force-unified={String(Boolean(props.forceUnified))}
    />
  ),
}))

import { LazyDiffPanel } from './LazyDiffPanel'

const DATA = {
  oldFile: { fileName: 'src/a.py', fileLang: null, content: null },
  newFile: { fileName: 'src/a.py', fileLang: null, content: null },
  hunks: ['--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n'],
}

describe('LazyDiffPanel', () => {
  it('says the renderer is loading, then hands the panel every prop', async () => {
    render(<LazyDiffPanel data={DATA} forceUnified />)

    expect(screen.getByTestId('diff-renderer-loading')).toHaveTextContent('loading diff renderer')
    const panel = await screen.findByTestId('diff-panel-stub')
    expect(panel).toHaveAttribute('data-filename', 'src/a.py')
    expect(panel).toHaveAttribute('data-force-unified', 'true')
    expect(screen.queryByTestId('diff-renderer-loading')).toBeNull()
  })
})
