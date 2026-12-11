// @vitest-environment node
// The real Vite build below runs esbuild, which refuses jsdom's TextEncoder.
import path from 'node:path'
import { build, type Rollup } from 'vite'
import { describe, expect, it } from 'vitest'
import uiConfig from '../vite.config'
import {
  bundledPackages,
  missingFromNotices,
  NOTICES_FILE,
  noticeProblems,
  packageRootOf,
  renderNotices,
  thirdPartyNotices,
  type PackageFiles,
} from './third-party-notices'

const PNPM = '/app/node_modules/.pnpm'

/** A reader over an in-memory node_modules: package root → what the disk would hold. */
function readerOf(disk: Record<string, PackageFiles>) {
  return (root: string): PackageFiles => disk[root] ?? { manifest: null, legalFiles: {} }
}

const CLSX_ROOT = `${PNPM}/clsx@2.1.1/node_modules/clsx`
const ELK_ROOT = `${PNPM}/elkjs@0.9.3/node_modules/elkjs`
const SCOPED_ROOT = `${PNPM}/@radix-ui+react-slot@1.2.4_react@19.2.0/node_modules/@radix-ui/react-slot`

const DISK: Record<string, PackageFiles> = {
  [CLSX_ROOT]: {
    manifest: { name: 'clsx', version: '2.1.1', license: 'MIT', repository: 'lukeed/clsx' },
    legalFiles: { license: 'MIT License\n\nCopyright (c) Luke Edwards\n' },
  },
  [ELK_ROOT]: {
    manifest: {
      name: 'elkjs',
      version: '0.9.3',
      license: 'EPL-2.0',
      repository: { type: 'git', url: 'git+https://github.com/kieler/elkjs.git' },
    },
    legalFiles: { 'LICENSE.md': 'Eclipse Public License - v 2.0\n' },
  },
  [SCOPED_ROOT]: {
    manifest: { name: '@radix-ui/react-slot', version: '1.2.4', license: 'MIT' },
    legalFiles: {},
  },
}

describe('packageRootOf', () => {
  it('reads the package root out of a pnpm module id', () => {
    expect(packageRootOf(`${CLSX_ROOT}/dist/clsx.mjs`)).toBe(CLSX_ROOT)
  })

  it('keeps the scope of a scoped package', () => {
    expect(packageRootOf(`${SCOPED_ROOT}/dist/index.mjs`)).toBe(SCOPED_ROOT)
  })

  it('takes the innermost node_modules of a nested layout', () => {
    const id = '/app/node_modules/outer/node_modules/inner/lib/x.js'
    expect(packageRootOf(id)).toBe('/app/node_modules/outer/node_modules/inner')
  })

  it("drops Rollup's virtual prefix and a query", () => {
    expect(packageRootOf(`\0${CLSX_ROOT}/dist/clsx.mjs?commonjs-proxy`)).toBe(CLSX_ROOT)
  })

  it('answers null for the application and for a virtual helper', () => {
    expect(packageRootOf('/app/src/main.tsx')).toBeNull()
    expect(packageRootOf('\0vite/preload-helper.js')).toBeNull()
  })

  it('reads a Windows path', () => {
    expect(packageRootOf('C:\\app\\node_modules\\clsx\\dist\\clsx.mjs')).toBe('C:\\app\\node_modules\\clsx')
  })
})

describe('bundledPackages', () => {
  const ids = [
    `${CLSX_ROOT}/dist/clsx.mjs`,
    `${ELK_ROOT}/lib/elk.bundled.js`,
    `${ELK_ROOT}/lib/main.js`,
    `${SCOPED_ROOT}/dist/index.mjs`,
    '/app/src/main.tsx',
  ]

  it('names each package once, with what its manifest declares, sorted by name', () => {
    const packages = bundledPackages(ids, readerOf(DISK))
    expect(packages.map((pkg) => `${pkg.name}@${pkg.version} ${pkg.license}`)).toEqual([
      '@radix-ui/react-slot@1.2.4 MIT',
      'clsx@2.1.1 MIT',
      'elkjs@0.9.3 EPL-2.0',
    ])
  })

  it('reads the old object forms of a license', () => {
    const root = `${PNPM}/old@1.0.0/node_modules/old`
    const listed = `${PNPM}/older@1.0.0/node_modules/older`
    const disk = {
      [root]: { manifest: { name: 'old', version: '1.0.0', license: { type: 'BSD-3-Clause' } }, legalFiles: {} },
      [listed]: { manifest: { name: 'older', version: '1.0.0', licenses: [{ type: 'MIT' }, { type: 'Apache-2.0' }] }, legalFiles: {} },
    }
    const packages = bundledPackages([`${root}/i.js`, `${listed}/i.js`], readerOf(disk))
    expect(packages.map((pkg) => pkg.license)).toEqual(['BSD-3-Clause', '(MIT OR Apache-2.0)'])
  })

  it('reads the license off the license file when the manifest declares none', () => {
    const root = `${PNPM}/khroma@2.1.0/node_modules/khroma`
    const text = 'The MIT License (MIT)\n\nCopyright (c) 2019-present Someone\n\nPermission is hereby granted, free of charge, to any person'
    const disk = { [root]: { manifest: { name: 'khroma', version: '2.1.0' }, legalFiles: { license: text } } }
    const [pkg] = bundledPackages([`${root}/i.js`], readerOf(disk))
    expect(pkg).toMatchObject({ license: 'MIT', licenseFrom: 'license file' })
    expect(renderNotices([pkg])).toContain('License: MIT (read from the license file; the manifest declares none)')
  })

  it('names a directory with no manifest rather than dropping it', () => {
    const root = `${PNPM}/ghost@1.0.0/node_modules/ghost`
    const packages = bundledPackages([`${root}/i.js`], readerOf({}))
    expect(packages).toHaveLength(1)
    expect(packages[0]).toMatchObject({ name: 'ghost', license: null })
  })
})

describe('noticeProblems', () => {
  it('refuses a bundled package that declares no license', () => {
    const root = `${PNPM}/mute@1.0.0/node_modules/mute`
    const disk = {
      ...DISK,
      [root]: { manifest: { name: 'mute', version: '1.0.0' }, legalFiles: { LICENSE: 'All rights reserved by nobody in particular.' } },
    }
    const packages = bundledPackages([`${root}/i.js`, `${CLSX_ROOT}/i.js`], readerOf(disk))
    expect(noticeProblems(packages)).toEqual(['mute@1.0.0 declares no license'])
  })

  it('has nothing to say about packages that declare one', () => {
    expect(noticeProblems(bundledPackages([`${CLSX_ROOT}/i.js`, `${ELK_ROOT}/i.js`], readerOf(DISK)))).toEqual([])
  })
})

describe('renderNotices', () => {
  const text = renderNotices(
    bundledPackages([`${CLSX_ROOT}/i.js`, `${ELK_ROOT}/i.js`, `${SCOPED_ROOT}/i.js`], readerOf(DISK)),
  )

  it('carries the text of every legal file a package ships', () => {
    expect(text).toContain('clsx 2.1.1\nLicense: MIT')
    expect(text).toContain('Copyright (c) Luke Edwards')
    expect(text).toContain('Eclipse Public License - v 2.0')
  })

  it('says where the source of a weak-copyleft package is', () => {
    const elk = text.slice(text.indexOf('elkjs 0.9.3'))
    expect(elk).toContain('Source code: git+https://github.com/kieler/elkjs.git')
    expect(elk).toContain('https://registry.npmjs.org/elkjs/-/elkjs-0.9.3.tgz')
  })

  it('says so when a package ships no license file, instead of staying silent', () => {
    const slot = text.slice(text.indexOf('@radix-ui/react-slot 1.2.4'))
    expect(slot).toContain('ships no license file')
    expect(slot).toContain('https://registry.npmjs.org/@radix-ui/react-slot/-/react-slot-1.2.4.tgz')
  })

  it('names every package in a header line', () => {
    expect(text.split('\n')).toEqual(expect.arrayContaining(['clsx 2.1.1', 'elkjs 0.9.3', '@radix-ui/react-slot 1.2.4']))
  })
})

/** A bundle the way Rollup hands it to generateBundle, with only the fields the gate reads. */
function bundleOf(ids: string[], notices?: string): Rollup.OutputBundle {
  const bundle: Record<string, unknown> = {
    'index.js': { type: 'chunk', fileName: 'index.js', modules: Object.fromEntries(ids.map((id) => [id, {}])) },
  }
  if (notices !== undefined) bundle[NOTICES_FILE] = { type: 'asset', fileName: NOTICES_FILE, source: notices }
  return bundle as Rollup.OutputBundle
}

describe('missingFromNotices', () => {
  const ids = [`${CLSX_ROOT}/i.js`, `${ELK_ROOT}/i.js`]
  const read = readerOf(DISK)

  it('passes a bundle whose notices name every package in it', () => {
    const notices = renderNotices(bundledPackages(ids, read))
    expect(missingFromNotices(bundleOf(ids, notices), read)).toEqual([])
  })

  it('refuses a bundle without the notices file', () => {
    expect(missingFromNotices(bundleOf(ids), read)).toEqual([`the bundle carries no ${NOTICES_FILE}`])
  })

  it('names a bundled package the notices leave out', () => {
    const notices = renderNotices(bundledPackages([ids[0]], read))
    expect(missingFromNotices(bundleOf(ids, notices), read)).toEqual([`${NOTICES_FILE} does not name elkjs 0.9.3`])
  })

  it('does not take a mention inside another text for a header', () => {
    const notices = renderNotices(bundledPackages([ids[0]], read)) + '\nbuilt with elkjs 0.9.3 in mind\n'
    expect(missingFromNotices(bundleOf(ids, notices), read)).toEqual([`${NOTICES_FILE} does not name elkjs 0.9.3`])
  })
})

const UI_ROOT = path.resolve(__dirname, '..')

/** Builds the fixture entry with Vite itself, so the module graph is the one Rollup reports. */
async function buildFixture(withNotices: boolean): Promise<Rollup.OutputBundle> {
  const output = (await build({
    root: UI_ROOT,
    configFile: false,
    logLevel: 'silent',
    plugins: withNotices ? [thirdPartyNotices()] : [],
    build: {
      write: false,
      rollupOptions: { input: path.join(__dirname, 'fixtures/notices-entry.ts'), preserveEntrySignatures: 'strict' },
    },
  })) as Rollup.RollupOutput
  const bundle: Rollup.OutputBundle = {}
  for (const out of output.output) bundle[out.fileName] = out
  return bundle
}

describe('a real Vite build', () => {
  it('carries a notices file naming the packages it bundled', async () => {
    const bundle = await buildFixture(true)
    expect(missingFromNotices(bundle)).toEqual([])
    const asset = bundle[NOTICES_FILE] as Rollup.OutputAsset
    expect(String(asset.source)).toMatch(/^clsx \d+\.\d+\.\d+$/m)
    expect(String(asset.source)).toMatch(/^zustand \d+\.\d+\.\d+$/m)
  }, 60_000)

  it('without the plugin is refused by the gate', async () => {
    expect(missingFromNotices(await buildFixture(false))).toEqual([`the bundle carries no ${NOTICES_FILE}`])
  }, 60_000)
})

describe('the UI build', () => {
  it('runs the notices plugin', () => {
    const names = (uiConfig.plugins ?? []).flat().map((plugin) => (plugin && 'name' in plugin ? plugin.name : null))
    expect(names).toContain('ai-council:third-party-notices')
  })
})
