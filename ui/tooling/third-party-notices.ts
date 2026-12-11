/**
 * The third-party licence notices of the production bundle (OC-6.18).
 *
 * What it does NOT see, said first: code that reaches the bundle without a path under
 * `node_modules` — Vite's and Rollup's own small runtime helpers (`\0vite/preload-helper`,
 * `\0commonjsHelpers`) and anything a plugin injects as text. And it reads what each package
 * ships: a package published without a licence file gets its declared licence and a pointer to
 * its source, not a copyright line nobody shipped.
 *
 * The list is derived from the module graph Rollup hands to `generateBundle` — the code the
 * bundle actually carries — not from the lockfile, which also names packages no chunk uses. The
 * notices file is written by the same build that writes the chunks, so the two cannot drift.
 */
import fs from 'node:fs'
import path from 'node:path'
import type { Plugin, Rollup } from 'vite'

/** Served from the bundle's root, next to `index.html`. */
export const NOTICES_FILE = 'third-party-licenses.txt'

/** What a package directory holds that the notices read. */
export interface PackageFiles {
  /** The parsed `package.json`, or null when the directory has none. */
  manifest: Record<string, unknown> | null
  /** Licence and notice files in the package's root: file name → text. */
  legalFiles: Record<string, string>
}

export type ReadPackage = (root: string) => PackageFiles

export interface BundledPackage {
  name: string
  version: string
  /** The SPDX expression of the package's license, or null when neither source names one. */
  license: string | null
  /** Where `license` was read: the manifest's field, or — when it has none — the license file's text. */
  licenseFrom: 'manifest' | 'license file'
  repository: string | null
  legalFiles: Record<string, string>
}

const LEGAL_FILE = /^(licen[cs]e|copying|notice)/i
/** Licences that ask the distributor to say where the source is. */
const SOURCE_OFFER = /\b(EPL|MPL|LGPL|CDDL|EUPL)-/

/** The root directory of the package a module id belongs to, or null for code outside node_modules. */
export function packageRootOf(moduleId: string): string | null {
  const id = moduleId.replace(/^\0/, '').replace(/\?.*$/, '')
  const match = /^(.*[\\/]node_modules[\\/])((?:@[^\\/]+[\\/])?[^\\/]+)/.exec(id)
  if (!match || match[2].startsWith('.')) return null
  return match[1] + match[2]
}

function declaredLicense(manifest: Record<string, unknown>): string | null {
  const typeOf = (value: unknown): string | null => {
    if (typeof value === 'string') return value
    if (value && typeof value === 'object' && typeof (value as { type?: unknown }).type === 'string') {
      return (value as { type: string }).type
    }
    return null
  }
  const single = typeOf(manifest.license)
  if (single) return single
  if (Array.isArray(manifest.licenses)) {
    const all = manifest.licenses.map(typeOf).filter((type): type is string => type !== null)
    if (all.length === 1) return all[0]
    if (all.length > 1) return `(${all.join(' OR ')})`
  }
  return null
}

/**
 * Licenses recognised by the opening of their text, for a package whose manifest names none.
 * The same markers as the dependency listing of the release tooling.
 */
const TEXT_MARKERS: Array<[RegExp, string]> = [
  [/PERMISSION IS HEREBY GRANTED, FREE OF CHARGE/, 'MIT'],
  [/APACHE LICENSE.*VERSION 2\.0/, 'Apache-2.0'],
  [/REDISTRIBUTION AND USE IN SOURCE AND BINARY FORMS.*(NEITHER THE NAME|ENDORSE OR PROMOTE)/, 'BSD-3-Clause'],
  [/REDISTRIBUTION AND USE IN SOURCE AND BINARY FORMS/, 'BSD-2-Clause'],
  [/PERMISSION TO USE, COPY, MODIFY, AND\/OR DISTRIBUTE THIS SOFTWARE FOR ANY PURPOSE.*PROVIDED THAT THE ABOVE COPYRIGHT NOTICE/, 'ISC'],
  [/MOZILLA PUBLIC LICENSE,? VERSION 2\.0/, 'MPL-2.0'],
  [/ECLIPSE PUBLIC LICENSE - V 2\.0/, 'EPL-2.0'],
]

function licenseOfText(text: string): string | null {
  const head = text.slice(0, 3000).split(/\s+/).join(' ').toUpperCase()
  return TEXT_MARKERS.find(([marker]) => marker.test(head))?.[1] ?? null
}

function repositoryOf(manifest: Record<string, unknown>): string | null {
  const repository = manifest.repository
  if (typeof repository === 'string') return repository
  if (repository && typeof repository === 'object' && typeof (repository as { url?: unknown }).url === 'string') {
    return (repository as { url: string }).url
  }
  return null
}

/** Every package the given modules come from, once, sorted by name and version. */
export function bundledPackages(moduleIds: Iterable<string>, read: ReadPackage): BundledPackage[] {
  const roots = new Set<string>()
  for (const id of moduleIds) {
    const root = packageRootOf(id)
    if (root) roots.add(root)
  }
  const byKey = new Map<string, BundledPackage>()
  for (const root of roots) {
    const { manifest, legalFiles } = read(root)
    const name = typeof manifest?.name === 'string' ? manifest.name : path.basename(root)
    const version = typeof manifest?.version === 'string' ? manifest.version : 'unknown'
    const declared = manifest ? declaredLicense(manifest) : null
    const fromText = Object.values(legalFiles).map(licenseOfText).find((license) => license !== null) ?? null
    byKey.set(`${name}@${version}`, {
      name,
      version,
      license: declared ?? fromText,
      licenseFrom: declared || !fromText ? 'manifest' : 'license file',
      repository: manifest ? repositoryOf(manifest) : null,
      legalFiles,
    })
  }
  return [...byKey.values()].sort((a, b) => a.name.localeCompare(b.name) || a.version.localeCompare(b.version))
}

/** What stops the bundle from being distributed: a package whose license neither its manifest nor its license file names. */
export function noticeProblems(packages: BundledPackage[]): string[] {
  return packages.filter((pkg) => !pkg.license).map((pkg) => `${pkg.name}@${pkg.version} declares no license`)
}

function tarballOf(pkg: BundledPackage): string {
  const base = pkg.name.split('/').pop() as string
  return `https://registry.npmjs.org/${pkg.name}/-/${base}-${pkg.version}.tgz`
}

function headerOf(pkg: BundledPackage): string {
  return `${pkg.name} ${pkg.version}`
}

function renderPackage(pkg: BundledPackage): string {
  const from = pkg.licenseFrom === 'license file' ? ' (read from the license file; the manifest declares none)' : ''
  const lines = [headerOf(pkg), `License: ${pkg.license ?? 'not declared'}${from}`]
  if (pkg.license && SOURCE_OFFER.test(pkg.license)) {
    lines.push(`Source code: ${[pkg.repository, tarballOf(pkg)].filter(Boolean).join(' and ')}`)
  }
  const files = Object.entries(pkg.legalFiles).sort(([a], [b]) => a.localeCompare(b))
  if (files.length === 0) {
    lines.push(`The package ships no license file; its full text and notices are in its source: ${pkg.repository ?? tarballOf(pkg)}`)
  }
  for (const [file, text] of files) lines.push('', `--- ${file} ---`, text.trimEnd())
  return lines.join('\n')
}

const RULE = '='.repeat(78)

export function renderNotices(packages: BundledPackage[]): string {
  const intro = [
    'Third-party software in this bundle',
    '',
    'The AI Council UI bundle includes the following packages. Each is distributed under its own',
    'license, reproduced below as the package ships it.',
  ].join('\n')
  return [intro, ...packages.map(renderPackage)].join(`\n\n${RULE}\n\n`) + '\n'
}

function moduleIdsOf(bundle: Rollup.OutputBundle): string[] {
  return Object.values(bundle).flatMap((out) => (out.type === 'chunk' ? Object.keys(out.modules) : []))
}

/** Reads a package directory from disk. */
export function readPackageFromDisk(root: string): PackageFiles {
  let manifest: Record<string, unknown> | null = null
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8')) as Record<string, unknown>
  } catch {
    manifest = null
  }
  const legalFiles: Record<string, string> = {}
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    if (entry.isFile() && LEGAL_FILE.test(entry.name)) {
      legalFiles[entry.name] = fs.readFileSync(path.join(root, entry.name), 'utf8')
    }
  }
  return { manifest, legalFiles }
}

/**
 * What a bundle's notices leave out: the whole file, or a package one of its chunks carries.
 *
 * A package counts as named only by its own header line (`<name> <version>`), so a mention inside
 * another package's licence text does not stand in for it.
 */
export function missingFromNotices(bundle: Rollup.OutputBundle, read: ReadPackage = readPackageFromDisk): string[] {
  const asset = bundle[NOTICES_FILE]
  if (!asset || asset.type !== 'asset') return [`the bundle carries no ${NOTICES_FILE}`]
  const headers = new Set(String(asset.source).split('\n'))
  return bundledPackages(moduleIdsOf(bundle), read)
    .filter((pkg) => !headers.has(headerOf(pkg)))
    .map((pkg) => `${NOTICES_FILE} does not name ${headerOf(pkg)}`)
}

/** Writes the notices file into the bundle; a bundled package with no declared licence fails the build. */
export function thirdPartyNotices(read: ReadPackage = readPackageFromDisk): Plugin {
  return {
    name: 'ai-council:third-party-notices',
    apply: 'build',
    generateBundle(_options, bundle) {
      const packages = bundledPackages(moduleIdsOf(bundle), read)
      const problems = noticeProblems(packages)
      if (problems.length > 0) {
        this.error(`the bundle carries code whose license is unknown:\n  ${problems.join('\n  ')}`)
      }
      this.emitFile({ type: 'asset', fileName: NOTICES_FILE, source: renderNotices(packages) })
    },
  }
}
