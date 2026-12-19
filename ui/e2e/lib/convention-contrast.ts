import type { Locator } from '@playwright/test'

export function measureBadgeContrast(badge: Locator) {
  return badge.evaluate(element => {
    function luminance(rgb: Uint8ClampedArray) {
      const linear = Array.from(rgb.slice(0, 3), channel => {
        const srgb = channel / 255
        return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    }

    const canvas = new OffscreenCanvas(1, 1)
    const context = canvas.getContext('2d')!
    const surfaces: string[] = []
    for (let node: Element | null = element; node; node = node.parentElement) {
      surfaces.unshift(getComputedStyle(node).backgroundColor)
    }
    for (const surface of surfaces) {
      context.fillStyle = surface
      context.fillRect(0, 0, 1, 1)
    }
    const background = context.getImageData(0, 0, 1, 1).data
    if (background[3] !== 255) throw new Error('Badge has no opaque backing surface')
    context.fillStyle = getComputedStyle(element).color
    context.fillRect(0, 0, 1, 1)
    const foreground = context.getImageData(0, 0, 1, 1).data
    const lightness = [luminance(foreground), luminance(background)].sort((a, b) => b - a)
    return {
      ratio: (lightness[0] + 0.05) / (lightness[1] + 0.05),
      background: Array.from(background.slice(0, 3)),
      foreground: Array.from(foreground.slice(0, 3)),
    }
  })
}
