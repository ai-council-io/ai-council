/**
 * Set up the global Prism instance so that prismjs language components
 * can attach their grammars. This module MUST be imported before any
 * `prismjs/components/prism-*` side-effect imports.
 */
import { Prism } from 'prism-react-renderer'

;(typeof globalThis !== 'undefined' ? globalThis : window).Prism = Prism

export { Prism }
