// The answer to creating or regenerating one's own API key (`POST /api/v1/profile/api-keys`).
export interface ApiKeyCreatedResponse {
  id: string
  name: string
  key_prefix: string
  raw_key: string
  // Install commands under this key — Linux and macOS (sh), Windows (PowerShell); a
  // <COUNCIL_HOST> placeholder when the server could not resolve the Council origin.
  install_command: string
  install_command_windows: string
}
