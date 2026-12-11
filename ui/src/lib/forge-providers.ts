/**
 * The git forges Council works with — a mirror of `ai_council_shared.forge_providers`
 * (ADR-213).
 *
 * The server's list is the source; this copy exists only because the browser cannot import
 * it. `tests/unit/test_shared/test_forge_providers_are_one_list.py` compares the two field by
 * field, and refuses any other file under `ui/src` that names two forges on one line — so a
 * forge added on one side alone fails the build instead of being routed down another forge's
 * road, or shown as a local project.
 *
 * What it does not hold: anything a single screen says about one forge (the words of its
 * settings card, the reviewer vocabulary of its listing). Those stay with the screen.
 */

export type ForgeProviderKey = 'gitlab' | 'github' | 'bitbucket'

/** What the forge sends a person back to Council with after they connect. */
export type ConnectStyle = 'oauth_code' | 'app_installation'

/** How a user's credential for a forge came to exist. */
export type ForgeAuthMethod = 'oauth_app' | 'personal_token' | 'app_installation'

export interface ForgeProviderSpec {
  key: ForgeProviderKey
  displayName: string
  connectStyle: ConnectStyle
  authMethods: readonly ForgeAuthMethod[]
  /** Whether a user's credential names the instance it was issued by. */
  needsInstanceUrl: boolean
  /** What the form pre-fills when the instance has one public address; '' otherwise. */
  defaultInstanceUrl: string
  /** What the forge calls a change request, and the sign it numbers them with. */
  changeNoun: string
  changeSigil: string
  /** The first segment of the line a merge request from a fork is reviewed on. */
  forkLinePrefix: string
}

export const FORGE_PROVIDERS: readonly ForgeProviderSpec[] = [
  {
    key: 'bitbucket',
    displayName: 'Bitbucket',
    connectStyle: 'oauth_code',
    authMethods: ['oauth_app', 'personal_token'],
    needsInstanceUrl: true,
    defaultInstanceUrl: 'https://bitbucket.org',
    changeNoun: 'pull request',
    changeSigil: '#',
    forkLinePrefix: 'pull-requests',
  },
  {
    key: 'gitlab',
    displayName: 'GitLab',
    connectStyle: 'oauth_code',
    authMethods: ['oauth_app'],
    needsInstanceUrl: true,
    defaultInstanceUrl: '',
    changeNoun: 'merge request',
    changeSigil: '!',
    forkLinePrefix: 'merge-requests',
  },
  {
    key: 'github',
    displayName: 'GitHub',
    connectStyle: 'app_installation',
    authMethods: ['app_installation'],
    needsInstanceUrl: false,
    defaultInstanceUrl: '',
    changeNoun: 'pull request',
    changeSigil: '#',
    forkLinePrefix: 'pull',
  },
]

/** The provider of a project whose code is a directory Council reads, not a forge. */
export const LOCAL_PROVIDER = 'local'

/** Every value a repository's `provider` may hold. */
export type ProjectProviderKey = ForgeProviderKey | typeof LOCAL_PROVIDER

const BY_KEY: ReadonlyMap<string, ForgeProviderSpec> = new Map(
  FORGE_PROVIDERS.map((spec) => [spec.key, spec]),
)

/** Whether `provider` names a forge (as opposed to `local`, nothing, or a value this UI
 *  does not know). */
export function isForge(provider: string | null | undefined): provider is ForgeProviderKey {
  return provider != null && BY_KEY.has(provider)
}

/** The forge named `provider`, or `undefined` for anything that is not one. */
export function forgeSpec(provider: string | null | undefined): ForgeProviderSpec | undefined {
  return provider == null ? undefined : BY_KEY.get(provider)
}

/** The forges in the order a person scans a list of them: by name. */
export function forgesByName(): ForgeProviderSpec[] {
  return [...FORGE_PROVIDERS].sort((a, b) => a.displayName.localeCompare(b.displayName))
}

/** A project's provider as a person reads it: the forge by its maker's name, or Local. */
export function providerDisplayName(provider: string | null | undefined): string {
  if (provider == null || provider === LOCAL_PROVIDER) return 'Local'
  return forgeSpec(provider)?.displayName ?? provider
}
