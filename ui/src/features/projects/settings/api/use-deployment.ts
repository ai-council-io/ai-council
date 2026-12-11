import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'

/**
 * The deployment section: how this project is started, and the files and
 * variables it needs to run that its repository deliberately does not carry.
 *
 * Values are write-only from the browser's point of view. The list endpoint
 * returns metadata and nothing else — a licence key rendered back into a page is
 * the leak this whole feature exists to avoid — so the UI can show WHAT is
 * stored and WHERE it lands, never its content.
 */

export interface DeploymentSecret {
  kind: 'file' | 'variable'
  name: string
  /** Empty for a file means "nobody knows where it belongs yet". */
  target_path: string
  description: string
}

interface DeploymentSecretList {
  secrets: DeploymentSecret[]
}

export interface DeploymentSecretInput {
  kind: 'file' | 'variable'
  name: string
  target_path?: string
  description?: string
  value?: string
  value_unchanged?: boolean
}

export const deploymentSecretsKey = (projectId: string) =>
  ['project', projectId, 'deployment', 'secrets'] as const

export function useDeploymentSecrets(projectId: string, enabled = true) {
  return useQuery<DeploymentSecretList>({
    queryKey: deploymentSecretsKey(projectId),
    queryFn: async () => {
      const resp = await apiClient.get<DeploymentSecretList>(
        `/projects/${projectId}/deployment/secrets`,
      )
      return resp.data
    },
    enabled,
  })
}

export function useUpsertDeploymentSecret(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<DeploymentSecret, Error, DeploymentSecretInput>({
    mutationFn: async (input) => {
      const resp = await apiClient.put<DeploymentSecret>(
        `/projects/${projectId}/deployment/secrets`,
        input,
      )
      return resp.data
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: deploymentSecretsKey(projectId),
      })
    },
  })
}

export function useDeleteDeploymentSecret(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<void, Error, { kind: string; name: string }>({
    mutationFn: async ({ kind, name }) => {
      await apiClient.delete(
        `/projects/${projectId}/deployment/secrets/${kind}/${encodeURIComponent(name)}`,
      )
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: deploymentSecretsKey(projectId),
      })
    },
  })
}

/**
 * The manifest rides in the project's settings blob rather than its own
 * endpoint: it is prose, not a secret, and the settings PATCH already carries
 * the same authority gate (its contents execute on the owner's VM).
 */
export function useSaveDeploymentManifest(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<void, Error, string>({
    mutationFn: async (manifest) => {
      await apiClient.patch(`/projects/${projectId}/settings`, {
        settings: { deployment_manifest: manifest },
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
    },
  })
}

/**
 * How this project is checked — the only source the end-of-turn checklist may take a command
 * from. Until something is recorded here, that checklist asks for the project's tests and
 * linters without naming a command: knowing a project uses Maven does not say which command
 * runs its tests, and a guessed command is an instruction nobody verified.
 *
 * The two keys are the ones the server reads in
 * `services/mcp-server/src/mcp_server/project_checks.py`. The settings PATCH merges at the top
 * level, so saving these leaves the deployment recipe alone and vice versa.
 */
export const CHECK_COMMANDS_KEY = 'check_commands'
export const CHECK_COMMANDS_EVIDENCE_KEY = 'check_commands_evidence'

export function useSaveCheckCommands(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<void, Error, string[]>({
    mutationFn: async (commands) => {
      await apiClient.patch(`/projects/${projectId}/settings`, {
        settings: {
          [CHECK_COMMANDS_KEY]: commands,
          // The provenance is replaced, not kept. It said what an agent OBSERVED when it ran
          // these; the lines are now somebody's edit, and letting the old sentence stand would
          // vouch for commands nobody ran — the exact laundering the recipe's evidence field
          // exists to prevent.
          [CHECK_COMMANDS_EVIDENCE_KEY]:
            `edited on the project's settings page on ${new Date().toISOString().slice(0, 10)}; `
            + 'no run was recorded with this edit',
        },
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
    },
  })
}
