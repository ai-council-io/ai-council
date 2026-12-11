import { StrictMode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { createBrowserRouter } from 'react-router'
import App from './App'
import type { UiExtension } from './extension'
import { appRoutes } from './router'

/**
 * Starts the UI with `extension` (ADR-230): the open build passes `openUi` from `main.tsx`, a
 * paid build its own extension from its own entry point. The router is built here, once.
 */
export function startUi(extension: UiExtension): Root {
  const router = createBrowserRouter(appRoutes(extension))
  const root = createRoot(document.getElementById('root')!)
  root.render(
    <StrictMode>
      <App extension={extension} router={router} />
    </StrictMode>,
  )
  return root
}
