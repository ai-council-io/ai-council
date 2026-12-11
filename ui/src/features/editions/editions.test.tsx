/**
 * The open build says what AI Council Enterprise adds (OC-D27): one catalog, a one-line hint and the
 * Editions page. A paid build replaces both through `UiExtension.editions`.
 */
import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { UiExtensionProvider, type UiExtension } from '@/app/extension'
import { EDITIONS_URL, ENTERPRISE_FEATURES, HINT_PLACES, TRIAL_DAYS, featureNames, featuresAt } from './catalog'
import { EnterpriseHint } from './EnterpriseHint'
import EditionsPage from './EditionsPage'
import { EditionsMenuItem } from './EditionsMenuItem'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'

function withExtension(extension: UiExtension, node: React.ReactNode) {
  return (
    <UiExtensionProvider value={extension}>
      <MemoryRouter>{node}</MemoryRouter>
    </UiExtensionProvider>
  )
}

describe('the catalog', () => {
  it("points at the site's pricing page and offers a 14-day trial (OC-D28, OC-D29)", () => {
    expect(EDITIONS_URL).toBe('https://aicouncil.io/pricing')
    expect(TRIAL_DAYS).toBe(14)
  })

  it('names each paid feature once, with what it is for', () => {
    const ids = ENTERPRISE_FEATURES.map((feature) => feature.id)
    expect(new Set(ids).size).toBe(ids.length)
    for (const feature of ENTERPRISE_FEATURES) {
      expect(feature.name).not.toBe('')
      expect(feature.summary).toMatch(/\.$/)
    }
  })

  // A program is where a project's work is planned and read back (ADR-236); the open build has no
  // Programs page, so the catalog is the one place that can say a paid build adds it.
  it('names the programs a project runs, and the screen where they stand', () => {
    const programs = ENTERPRISE_FEATURES.find((feature) => feature.id === 'programs')

    expect(programs?.name).toBe('Programs')
    expect(programs?.summary).toMatch(/program/i)
    expect(programs?.place).toBe('programs')
  })

  it('names the one place document sources read from: a Google Drive folder (docsource-service)', () => {
    const documents = ENTERPRISE_FEATURES.find((feature) => feature.id === 'document-sources')
    expect(documents?.summary).toMatch(/Google Drive/)
    expect(documents?.summary).not.toMatch(/wiki/i)
  })
})

describe('EnterpriseHint in the open build', () => {
  it("names every feature of its place in one line and links to the site in a new tab", () => {
    render(withExtension({}, <EnterpriseHint place="forges" />))

    expect(screen.getByText(/Available in AI Council Enterprise: GitLab and Bitbucket\./)).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /learn more/i })
    expect(link).toHaveAttribute('href', EDITIONS_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
  })

  it('names a place of one feature alone', () => {
    render(withExtension({}, <EnterpriseHint place="companies" />))

    expect(screen.getByText(/Available in AI Council Enterprise: Several companies\./)).toBeInTheDocument()
  })

  it('names the programs on the place a program would stand', () => {
    render(withExtension({}, <EnterpriseHint place="programs" />))

    expect(screen.getByText(/Available in AI Council Enterprise: Programs\./)).toBeInTheDocument()
  })
})

describe('the catalog places every feature', () => {
  it('joins three or more names with commas and a final "and"', () => {
    expect(featureNames(['A', 'B', 'C'])).toBe('A, B and C')
    expect(featureNames(['A', 'B'])).toBe('A and B')
    expect(featureNames(['A'])).toBe('A')
  })

  it('gives each place at least one feature', () => {
    for (const place of HINT_PLACES) {
      expect(featuresAt(place).length).toBeGreaterThan(0)
    }
  })
})

describe('EnterpriseHint in a build that replaces it', () => {
  it('renders what the extension gives instead', () => {
    const extension: UiExtension = { editions: { name: 'Enterprise', Hint: () => null, Page: () => <p>paid page</p> } }

    const { container } = render(withExtension(extension, <EnterpriseHint place="forges" />))

    expect(container).toBeEmptyDOMElement()
  })
})

describe('the Editions page in the open build', () => {
  it('lists every feature of the catalog under Enterprise', () => {
    render(withExtension({}, <EditionsPage />))

    const enterprise = screen.getByRole('region', { name: /what enterprise adds/i })
    for (const feature of ENTERPRISE_FEATURES) {
      expect(within(enterprise).getByText(feature.name)).toBeInTheDocument()
    }
  })

  it('offers the trial and the site, both on the address the catalog names', () => {
    render(withExtension({}, <EditionsPage />))

    expect(screen.getByRole('link', { name: `Request a ${TRIAL_DAYS}-day trial` })).toHaveAttribute('href', EDITIONS_URL)
    expect(screen.getByRole('link', { name: /learn more/i })).toHaveAttribute('href', EDITIONS_URL)
  })

  it('says the data stays when this installation moves to Enterprise — proven on a clean VM (OC-10.3)', () => {
    render(withExtension({}, <EditionsPage />))

    const move = screen.getByRole('region', { name: /moving to enterprise/i })
    expect(within(move).getByText(/your data stays/i)).toBeInTheDocument()
    expect(move.textContent).toMatch(/same machine/i)
    expect(move.textContent).toMatch(/same administrator password/i)
  })
})

describe('the Editions page in a build that replaces it', () => {
  it("renders the extension's page", () => {
    const extension: UiExtension = { editions: { name: 'Enterprise', Hint: () => null, Page: () => <p>paid page</p> } }

    render(withExtension(extension, <EditionsPage />))

    expect(screen.getByText('paid page')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /enterprise/i })).not.toBeInTheDocument()
  })
})

describe('the account menu names the edition', () => {
  function openMenu(extension: UiExtension) {
    render(
      withExtension(
        extension,
        <DropdownMenu open>
          <DropdownMenuTrigger>menu</DropdownMenuTrigger>
          <DropdownMenuContent>
            <EditionsMenuItem />
          </DropdownMenuContent>
        </DropdownMenu>,
      ),
    )
    return screen.getByRole('menuitem', { name: /editions/i })
  }

  it('as Community in the open build', () => {
    expect(openMenu({})).toHaveTextContent(/^Editions\s*Community$/)
  })

  it("as the extension's edition in a build that has one", () => {
    const extension: UiExtension = { editions: { name: 'Enterprise', Hint: () => null, Page: () => null } }
    expect(openMenu(extension)).toHaveTextContent(/^Editions\s*Enterprise$/)
  })
})
