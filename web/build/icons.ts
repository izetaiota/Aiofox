/**
 * 把界面用到的图标打进包里。
 *
 * Art Design Pro 的图标默认在运行时从 Iconify 的 CDN 取，内网里取不到。这里在构建时找出源码里
 * 写死的图标名（ri:xxx），只把这些图标从 @iconify-json/ri 里取出来，交给
 * src/utils/ui/iconify-loader.ts 注册。开发时为了省事给整套图标。
 *
 * @module build/icons
 */
import { readdirSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Plugin } from 'vite'

const VIRTUAL = 'virtual:aiofox-icons'
const RESOLVED = `\0${VIRTUAL}`
/** 源码里写成字面量的图标名：'ri:home-line' */
const NAME = /['"`](ri:[a-z0-9][a-z0-9-]*)['"`]/g
const SRC = fileURLToPath(new URL('../src', import.meta.url))

interface IconSet {
  prefix: string
  width: number
  height: number
  icons: Record<string, { body: string }>
  aliases?: Record<string, { parent: string }>
}

function sources(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) return sources(path)
    return /\.(vue|ts)$/.test(entry.name) ? [path] : []
  })
}

/** 只留下用到的图标；名字写错的在这里报错，免得界面上悄悄少一个图标 */
function picked(set: IconSet, used: Set<string>): IconSet {
  const icons: IconSet['icons'] = {}
  for (const name of used) {
    const parent = set.aliases?.[name]?.parent
    const icon = set.icons[name] || (parent ? set.icons[parent] : undefined)
    if (!icon) throw new Error(`no such icon in the Remix Icon set: ${name}`)
    icons[name] = icon
  }
  return { prefix: set.prefix, width: set.width, height: set.height, icons }
}

export default function bundledIcons(): Plugin {
  let production = false
  return {
    name: 'aiofox:bundled-icons',
    configResolved(config) {
      production = config.command === 'build'
    },
    resolveId(id) {
      return id === VIRTUAL ? RESOLVED : null
    },
    load(id) {
      if (id !== RESOLVED) return null
      const set: IconSet = JSON.parse(
        readFileSync(createRequire(import.meta.url).resolve('@iconify-json/ri/icons.json'), 'utf-8')
      )
      if (!production) return `export default ${JSON.stringify(set)}`

      const used = new Set<string>()
      for (const path of sources(SRC)) {
        for (const match of readFileSync(path, 'utf-8').matchAll(NAME)) {
          used.add(match[1].slice(set.prefix.length + 1))
        }
      }
      return `export default ${JSON.stringify(picked(set, used))}`
    }
  }
}
