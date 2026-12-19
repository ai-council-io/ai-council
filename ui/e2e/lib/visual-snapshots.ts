import { createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { expect, type Page, type TestInfo } from '@playwright/test'

export const sha256 = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex')

export async function saveArtifact(path: string, value: string | Buffer) {
  await mkdir(dirname(path), { recursive: true })
  await writeFile(path, value)
}

export async function saveJson(path: string, value: unknown) {
  await saveArtifact(path, `${JSON.stringify(value, null, 2)}\n`)
}

async function pixelDifference(page: Page, expected: Buffer, actual: Buffer) {
  return page.evaluate(async (images) => {
    const [before, after] = await Promise.all(images.map(async (png) => {
      const image = new Image()
      image.src = `data:image/png;base64,${png}`
      await image.decode()
      return image
    }))
    const width = Math.max(before.width, after.width)
    const height = Math.max(before.height, after.height)
    const canvas = document.createElement('canvas')
    Object.assign(canvas, { width, height })
    const context = canvas.getContext('2d', { willReadFrequently: true, colorSpace: 'srgb' })!
    const pixels = (image: HTMLImageElement) => {
      context.clearRect(0, 0, width, height)
      context.drawImage(image, 0, 0)
      return context.getImageData(0, 0, width, height)
    }
    const baseline = pixels(before).data
    const candidate = pixels(after).data
    const difference = context.createImageData(width, height)
    let changedPixels = 0
    let left = width, top = height, right = 0, bottom = 0
    for (let i = 0; i < baseline.length; i += 4) {
      const x = (i / 4) % width
      const y = Math.floor(i / 4 / width)
      const outside = (x >= before.width || y >= before.height) !== (x >= after.width || y >= after.height)
      const changed = outside || baseline[i] !== candidate[i] || baseline[i + 1] !== candidate[i + 1]
        || baseline[i + 2] !== candidate[i + 2] || baseline[i + 3] !== candidate[i + 3]
      if (changed) {
        changedPixels++
        left = Math.min(left, x)
        top = Math.min(top, y)
        right = Math.max(right, x + 1)
        bottom = Math.max(bottom, y + 1)
        difference.data.set([225, 29, 72, 255], i)
      } else {
        const gray = Math.round((candidate[i] + candidate[i + 1] + candidate[i + 2]) / 3)
        difference.data.set([gray, gray, gray, 150], i)
      }
    }
    context.putImageData(difference, 0, 0)
    return {
      changedPixels, bounds: changedPixels ? { left, top, right, bottom } : null,
      expectedSize: [before.width, before.height], actualSize: [after.width, after.height],
      png: canvas.toDataURL('image/png').split(',')[1],
    }
  }, [expected, actual].map((image) => image.toString('base64')))
}

export async function compareImage(page: Page, info: TestInfo, label: string, images: { expected: Buffer; actual: Buffer }) {
  const { expected, actual } = images
  const { png, ...summary } = await pixelDifference(page, expected, actual)
  if (summary.changedPixels > 0) {
    const path = info.outputPath(`${label}.png`)
    await saveArtifact(path, Buffer.from(png, 'base64'))
    await info.attach(label, { path, contentType: 'image/png' })
  }
  return summary
}

export async function readReference(reference: string, name: string) {
  return readFile(join(reference, `${name}.png`))
}

export async function screenshot(page: Page) {
  await page.evaluate(async () => {
    await document.fonts.ready
    await Promise.all(Array.from(document.images, (image) => image.decode()))
  })
  const options = { animations: 'disabled', caret: 'hide', scale: 'css' } as const
  let previous: Buffer | undefined
  let current: Buffer | undefined
  await expect.poll(async () => {
    previous = current
    current = await page.screenshot(options)
    return previous?.equals(current) ?? false
  }, { message: 'two consecutive screenshots must match before capture' }).toBe(true)
  return current!
}
