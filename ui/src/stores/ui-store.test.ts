import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useUiStore } from './ui-store'

describe('ui-store', () => {
  beforeEach(() => {
    useUiStore.setState({ sidebarOpen: true, theme: 'dark' })
    localStorage.clear()
  })

  describe('sidebar', () => {
    it('toggles sidebar', () => {
      expect(useUiStore.getState().sidebarOpen).toBe(true)

      useUiStore.getState().toggleSidebar()
      expect(useUiStore.getState().sidebarOpen).toBe(false)

      useUiStore.getState().toggleSidebar()
      expect(useUiStore.getState().sidebarOpen).toBe(true)
    })

    it('sets sidebar open state directly', () => {
      useUiStore.getState().setSidebarOpen(false)
      expect(useUiStore.getState().sidebarOpen).toBe(false)

      useUiStore.getState().setSidebarOpen(true)
      expect(useUiStore.getState().sidebarOpen).toBe(true)
    })
  })

  describe('theme', () => {
    it('sets dark theme and adds class to document', () => {
      useUiStore.getState().setTheme('dark')
      expect(useUiStore.getState().theme).toBe('dark')
      expect(document.documentElement.classList.contains('dark')).toBe(true)
    })

    it('sets light theme and removes dark class', () => {
      document.documentElement.classList.add('dark')

      useUiStore.getState().setTheme('light')
      expect(useUiStore.getState().theme).toBe('light')
      expect(document.documentElement.classList.contains('dark')).toBe(false)
    })

    it('sets system theme based on media query', () => {
      const matchMedia = vi.fn().mockReturnValue({ matches: true })
      vi.stubGlobal('matchMedia', matchMedia)

      useUiStore.getState().setTheme('system')
      expect(useUiStore.getState().theme).toBe('system')
      expect(matchMedia).toHaveBeenCalledWith('(prefers-color-scheme: dark)')
      expect(document.documentElement.classList.contains('dark')).toBe(true)

      vi.unstubAllGlobals()
    })

    it('sets system theme light when no preference', () => {
      const matchMedia = vi.fn().mockReturnValue({ matches: false })
      vi.stubGlobal('matchMedia', matchMedia)

      useUiStore.getState().setTheme('system')
      expect(document.documentElement.classList.contains('dark')).toBe(false)

      vi.unstubAllGlobals()
    })
  })
})
