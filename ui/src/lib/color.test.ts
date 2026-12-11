import { describe, expect, it } from 'vitest'
import { contrastRatio, fitToSrgb, mixOklch, oklchToHex, parseCssColor, parseOklch, rgbToOklch, shiftLightness } from './color'

describe('parseOklch', () => {
  it('reads the unitless form the app tokens are written in', () => {
    expect(parseOklch('oklch(0.145 0 0)')).toEqual({ l: 0.145, c: 0, h: 0 })
    expect(parseOklch(' oklch(0.577 0.245 27.325) ')).toEqual({ l: 0.577, c: 0.245, h: 27.325 })
  })

  it('reads the percentage form Tailwind writes its palette in, and ignores alpha', () => {
    expect(parseOklch('oklch(76.9% 0.188 70.08)')).toEqual({ l: 0.769, c: 0.188, h: 70.08 })
    expect(parseOklch('oklch(0.5 0.1 200 / 0.4)')).toEqual({ l: 0.5, c: 0.1, h: 200 })
  })

  it('says it cannot read anything else, rather than guessing', () => {
    expect(parseOklch('#ffffff')).toBeNull()
    expect(parseOklch('')).toBeNull()
    expect(parseOklch('oklch(none 0 0)')).toBeNull()
  })
})

describe('oklchToHex', () => {
  it('matches known values of the app tokens and the Tailwind palette', () => {
    expect(oklchToHex({ l: 1, c: 0, h: 0 })).toBe('#ffffff')
    expect(oklchToHex({ l: 0, c: 0, h: 0 })).toBe('#000000')
    expect(oklchToHex({ l: 0.145, c: 0, h: 0 })).toBe('#0a0a0a') // foreground
    expect(oklchToHex({ l: 0.556, c: 0, h: 0 })).toBe('#737373') // muted-foreground
    expect(oklchToHex({ l: 0.922, c: 0, h: 0 })).toBe('#e5e5e5') // border
    expect(oklchToHex({ l: 0.577, c: 0.245, h: 27.325 })).toBe('#e7000b') // red-600
  })

  it('clips a colour outside sRGB instead of wrapping around', () => {
    expect(oklchToHex({ l: 0.9, c: 0.4, h: 140 })).toMatch(/^#[0-9a-f]{6}$/)
  })
})

describe('parseCssColor', () => {
  it('reads the colour forms diagram authors write', () => {
    expect(parseCssColor('#fff')).toEqual([255, 255, 255])
    expect(parseCssColor('#FF6347')).toEqual([255, 99, 71])
    expect(parseCssColor('#f0f8')).toEqual([255, 0, 255])
    expect(parseCssColor('#1e3a5fcc')).toEqual([30, 58, 95])
    expect(parseCssColor('rgb(255, 240, 240)')).toEqual([255, 240, 240])
    expect(parseCssColor('rgba(1,2,3,0.5)')).toEqual([1, 2, 3])
    expect(parseCssColor('oklch(0.145 0 0)')).toEqual([10, 10, 10])
  })

  it('does not pretend to know a name or a malformed value', () => {
    expect(parseCssColor('red')).toBeNull()
    expect(parseCssColor('#12')).toBeNull()
    expect(parseCssColor('rgb(1,2)')).toBeNull()
  })
})

describe('rgbToOklch', () => {
  it('round-trips through oklch within a unit of sRGB', () => {
    for (const hex of ['#3b82f6', '#16a34a', '#f59e0b', '#1e3a5f', '#fde8e8', '#808080']) {
      const rgb = parseCssColor(hex) as [number, number, number]
      const back = parseCssColor(oklchToHex(rgbToOklch(rgb))) as [number, number, number]
      back.forEach((channel, i) => expect(Math.abs(channel - rgb[i])).toBeLessThanOrEqual(1))
    }
  })

  it('reports a grey as achromatic', () => {
    expect(rgbToOklch([128, 128, 128]).c).toBeLessThan(0.001)
  })
})

describe('contrastRatio', () => {
  it('is 21:1 for black on white and 1:1 for a colour on itself', () => {
    const white = { l: 1, c: 0, h: 0 }
    const black = { l: 0, c: 0, h: 0 }
    expect(contrastRatio(black, white)).toBeCloseTo(21, 1)
    expect(contrastRatio(white, black)).toBeCloseTo(21, 1)
    expect(contrastRatio(white, white)).toBeCloseTo(1, 5)
  })
})

describe('shiftLightness and mixOklch', () => {
  it('moves lightness and clamps it to the valid range', () => {
    expect(shiftLightness({ l: 0.145, c: 0, h: 0 }, 0.06).l).toBeCloseTo(0.205, 5)
    expect(shiftLightness({ l: 0.98, c: 0.01, h: 90 }, 0.1).l).toBe(1)
  })

  it('mixes two colours in OKLab, ends included', () => {
    const a = { l: 0.556, c: 0, h: 0 }
    const b = { l: 1, c: 0, h: 0 }
    expect(mixOklch(a, b, 0).l).toBeCloseTo(0.556, 5)
    expect(mixOklch(a, b, 1).l).toBeCloseTo(1, 5)
    expect(mixOklch(a, b, 0.25).l).toBeCloseTo(0.667, 5)
  })
})

describe('fitToSrgb', () => {
  const hueDistance = (a: number, b: number) => {
    const d = Math.abs(a - b) % 360
    return d > 180 ? 360 - d : d
  }

  it('leaves a colour sRGB can show as it is', () => {
    const inside = { l: 0.7, c: 0.1, h: 150 }
    expect(fitToSrgb(inside)).toEqual(inside)
  })

  it('brings a colour sRGB cannot show inside by lowering its chroma, keeping lightness and hue', () => {
    // A pale blue: at this lightness sRGB holds far less chroma at 255° than asked. Clipping the
    // channels instead turns it teal — measured 15° off before this existed.
    const pale = { l: 0.945, c: 0.045, h: 254.6 }
    const fitted = fitToSrgb(pale)
    expect(fitted.l).toBe(pale.l)
    expect(fitted.h).toBe(pale.h)
    expect(fitted.c).toBeLessThan(pale.c)
    expect(fitted.c).toBeGreaterThan(0)
    const back = rgbToOklch(parseCssColor(oklchToHex(fitted))!)
    expect(hueDistance(back.h, pale.h)).toBeLessThan(6)
    expect(hueDistance(rgbToOklch(parseCssColor(oklchToHex(pale))!).h, pale.h)).toBeGreaterThan(10)
  })
})
