import { useEffect, useState } from 'react'

/**
 * Whether the app is in dark mode right now, re-rendering the caller when it flips.
 *
 * The theme is a class on `<html>` (`ui-store.setTheme`), so this watches that class rather
 * than the store: `system` mode resolves to the class too, and a component that paints in
 * JavaScript — a syntax theme, a diagram whose colours are baked into its SVG — needs the
 * resolved answer, not the setting.
 */
export function useIsDark(): boolean {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'))
  useEffect(() => {
    const observer = new MutationObserver(() => {
      setDark(document.documentElement.classList.contains('dark'))
    })
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [])
  return dark
}
