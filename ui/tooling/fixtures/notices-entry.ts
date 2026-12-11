// The entry of the real Vite build in third-party-notices.test.ts: two packages from the UI's own
// node_modules, so the build's module graph names them the way it names them in the product.
import { clsx } from 'clsx'
import { createStore } from 'zustand/vanilla'

export const store = createStore(() => ({ className: clsx('a', { b: true }) }))
