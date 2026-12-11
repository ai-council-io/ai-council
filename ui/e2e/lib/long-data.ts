import type { Page } from '@playwright/test'
import type { ArchitectureResponse, Project } from '../../src/types/api'
import type { DeploymentSecret } from '../../src/features/projects/settings/api/use-deployment'

/**
 * Long values for the two pages that pushed a phone sideways only on projects whose data is long
 * (KR-52): Compliance → Architecture by 69 px and Settings → Deployment by 36–39 px on ai_council,
 * while the sweep's own project drew both inside the screen.
 *
 * WHAT THIS DOES NOT DO: it creates nothing on the stand. The architecture answer and the secret
 * list are answered in the browser; the project answer is the server's own with four settings
 * replaced. Use it for what the page DRAWS from these values, never for what the server holds.
 *
 * The values are this base's own shape: unbreakable identifiers with underscores (the group names
 * and the pattern participants ai_council's analysis produced), and a test path with no hyphen,
 * which a browser can break nowhere. The settings keys are the ones their writers store:
 * `deployment_manifest_evidence` — `mcp_server/tools/deployment.py`; `check_commands` and
 * `check_commands_evidence` — `mcp_server/project_checks.py`.
 */
export const LONG_GROUP_NAMES = [
  'ai_council_analysis_plugins_registry',
  'resumable_turn_stream_checkpoints',
  'ai_council_shared_knowledge_review',
]

export const LONG_PARTICIPANT = 'KnowledgeReviewCalibrationSetRepository'

/** A real test path of this repository: no space and no hyphen, so nothing breaks it. */
export const UNBREAKABLE_PATH = 'tests/unit/test_architecture/test_no_function_grows_past_the_size_limits.py'

export const LONG_SECRET_NAME = 'AI_COUNCIL_TELEMETRY_INGEST_SHARED_SECRET'

function architecture(projectId: string): ArchitectureResponse {
  return {
    architecture_style: 'microservices',
    groups: LONG_GROUP_NAMES.map((name) => ({
      fqn: `${projectId}::archgroup/${name}`,
      name,
      group_type: 'module',
      layer_order: -1,
      architecture_style: 'microservices',
      members: [`${name}.common`, `${name}.registry_of_everything_it_knows`],
    })),
    // A violation draws the second badge of the row, beside the style.
    violations: [
      {
        source_group: LONG_GROUP_NAMES[0],
        target_group: LONG_GROUP_NAMES[1],
        source_layer: 1,
        target_layer: 2,
        evidence: [],
      },
    ],
    patterns: [
      {
        fqn: `${projectId}::pattern/repository-0`,
        pattern_type: 'repository',
        level: 'design',
        confidence: 0.5,
        participants: [
          { fqn: `graph_service.domain.knowledge_review.${LONG_PARTICIPANT}`, name: LONG_PARTICIPANT, role: 'repository_interface' },
          { fqn: 'graph_service.domain.knowledge_review.KnowledgeReviewHealthReport', name: 'KnowledgeReviewHealthReport', role: 'repository_interface' },
        ],
      },
    ],
  }
}

/** Answer Compliance → Architecture of `projectId` with long names. */
export async function serveLongArchitecture(page: Page, projectId: string): Promise<void> {
  const body = architecture(projectId)
  await page.route(new RegExp(`/api/v1/projects/${projectId}/architecture(\\?|$)`), (route) =>
    route.request().method() === 'GET' ? route.fulfill({ json: body }) : route.continue(),
  )
}

export const LONG_SECRETS: DeploymentSecret[] = [
  { kind: 'variable', name: LONG_SECRET_NAME, target_path: '', description: `Read by ${UNBREAKABLE_PATH}` },
  { kind: 'file', name: '.env', target_path: UNBREAKABLE_PATH, description: 'Council licence and database credentials' },
]

const LONG_RECIPE: Record<string, unknown> = {
  deployment_manifest_evidence: `Brought up on the stand; ${UNBREAKABLE_PATH} passed.`,
  check_commands: [`the size gate passes — \`uv run --frozen pytest ${UNBREAKABLE_PATH}\``],
  check_commands_evidence: `Ran ${UNBREAKABLE_PATH}: 10 passed.`,
}

/** Answer Settings → Deployment of `projectId` with a long recipe and long secrets. */
export async function serveLongDeployment(page: Page, projectId: string): Promise<void> {
  await page.route(new RegExp(`/api/v1/projects/${projectId}(\\?|$)`), async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const project = (await response.json()) as Project
    project.settings = { ...project.settings, ...LONG_RECIPE } as Project['settings']
    return route.fulfill({ response, json: project })
  })
  await page.route(new RegExp(`/api/v1/projects/${projectId}/deployment/secrets(\\?|$)`), (route) =>
    route.request().method() === 'GET' ? route.fulfill({ json: { secrets: LONG_SECRETS } }) : route.continue(),
  )
}
