import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export type Theme = 'light' | 'dark' | 'system'

/** Language code for AI responses. 'auto' = match question language. */
export type ResponseLanguage = 'auto' | 'ru' | 'en' | 'de' | 'fr' | 'es' | 'zh' | 'ja' | 'ko'

export const LANGUAGE_LABELS: Record<ResponseLanguage, string> = {
  auto: 'Auto',
  ru: 'Русский',
  en: 'English',
  de: 'Deutsch',
  fr: 'Français',
  es: 'Español',
  zh: '中文',
  ja: '日本語',
  ko: '한국어',
}

interface UiState {
  sidebarOpen: boolean
  theme: Theme
  responseLanguage: ResponseLanguage
  lastProjectId: string | null
  toggleSidebar: () => void
  setSidebarOpen: (open: boolean) => void
  setTheme: (theme: Theme) => void
  setResponseLanguage: (lang: ResponseLanguage) => void
  setLastProjectId: (id: string | null) => void
}

export const useUiStore = create<UiState>()(
  persist(
    (set) => ({
      sidebarOpen: true,
      theme: 'light',
      responseLanguage: 'auto',
      lastProjectId: null,
      toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
      setSidebarOpen: (open) => set({ sidebarOpen: open }),
      setLastProjectId: (id) => set({ lastProjectId: id }),
      setTheme: (theme) => {
        const root = document.documentElement
        if (theme === 'dark') {
          root.classList.add('dark')
        } else if (theme === 'light') {
          root.classList.remove('dark')
        } else {
          // system
          if (window.matchMedia('(prefers-color-scheme: dark)').matches) {
            root.classList.add('dark')
          } else {
            root.classList.remove('dark')
          }
        }
        set({ theme })
      },
      setResponseLanguage: (lang) => set({ responseLanguage: lang }),
    }),
    {
      name: 'ui-store',
    },
  ),
)
