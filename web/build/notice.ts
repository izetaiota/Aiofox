/**
 * 把第三方许可声明和界面放在一起。
 *
 * 界面把 Vue、Element Plus、ECharts 这些开源包的代码打了进去，它们的许可要求随附版权声明和许可全文。
 * web/NOTICE 是手写的开头（界面基于的模板）；这里在构建结束时问 pnpm 要运行时依赖的清单，按包名排序接在
 * 后面，和界面写在一起。清单只取自 lockfile 和各个包自带的文件，换一台机器构建结果也一样。
 *
 * @module build/notice
 */
import { execSync } from 'node:child_process'
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Plugin } from 'vite'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
/** 包根目录下这些名字的文件是许可（ECharts 还带着 NOTICE 和一个 licenses 目录） */
const LICENSE_FILE = /^(licen[cs]e|copying|notice)/i
/** 内容进了包、却列在开发依赖里的包：图标的数据来自它 */
const BUNDLED_DEV_DEPENDENCIES = ['@iconify-json/ri']
const RULE = '-'.repeat(78)

interface PackageJson {
  name: string
  version: string
  license?: string | { type?: string }
  homepage?: string
  repository?: string | { url?: string }
  os?: string[]
  cpu?: string[]
}

interface Installed {
  name: string
  versions: string[]
  license: string
  homepage: string
  /** 包自带的许可文件：相对包目录的路径和内容 */
  files: { name: string; text: string }[]
}

/** pnpm 列出的运行时依赖（dependencies 和它们依赖的包）所在的目录 */
function productionDirectories(): string[] {
  let listed: string
  try {
    listed = execSync('pnpm licenses list --prod --json', {
      cwd: ROOT,
      encoding: 'utf-8',
      stdio: ['ignore', 'pipe', 'pipe']
    })
  } catch (error) {
    throw new Error(`cannot list the dependencies' licences with "pnpm licenses list": ${error}`)
  }
  const byLicence: Record<string, { paths: string[] }[]> = JSON.parse(
    listed.slice(listed.indexOf('{'))
  )
  return Object.values(byLicence).flatMap((packages) => packages.flatMap((pkg) => pkg.paths))
}

function readPackage(directory: string): Installed {
  const pkg = JSON.parse(readFileSync(join(directory, 'package.json'), 'utf-8')) as PackageJson
  const files = readdirSync(directory)
    .filter((name) => LICENSE_FILE.test(name))
    .sort()
    .flatMap((name) => {
      const path = join(directory, name)
      if (!statSync(path).isDirectory()) return [name]
      return readdirSync(path)
        .filter((file) => statSync(join(path, file)).isFile())
        .sort()
        .map((file) => `${name}/${file}`)
    })
  const repository = typeof pkg.repository === 'string' ? pkg.repository : pkg.repository?.url
  return {
    name: pkg.name,
    versions: [pkg.version],
    license: typeof pkg.license === 'string' ? pkg.license : (pkg.license?.type ?? 'UNKNOWN'),
    homepage: (pkg.homepage || repository || '').replace(/^git\+/, '').replace(/\.git$/, ''),
    files: files.map((name) => ({
      name,
      text: readFileSync(join(directory, name), 'utf-8').replace(/\r\n/g, '\n').trimEnd()
    }))
  }
}

/** 装了的运行时依赖，按包名排序；同一个包的几个版本并成一条 */
function installed(): Installed[] {
  const directories = productionDirectories().filter((directory) => {
    // 各平台自己的二进制包（esbuild、rollup、lightningcss 的可执行文件）只在构建时用，
    // 不进包，而且换一台机器就是另一批
    const { os, cpu } = JSON.parse(
      readFileSync(join(directory, 'package.json'), 'utf-8')
    ) as PackageJson
    return !os && !cpu
  })
  const groups = new Map<string, Installed>()
  for (const directory of [
    ...directories,
    ...BUNDLED_DEV_DEPENDENCIES.map((name) => join(ROOT, 'node_modules', name))
  ]) {
    const pkg = readPackage(directory)
    const group = groups.get(pkg.name)
    if (!group) {
      groups.set(pkg.name, pkg)
      continue
    }
    for (const version of pkg.versions) {
      if (!group.versions.includes(version)) group.versions.push(version)
    }
    // 版本之间的许可文件不一样就各附一份
    for (const file of pkg.files) {
      if (!group.files.some((known) => known.text === file.text)) group.files.push(file)
    }
  }
  return [...groups.values()].sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
}

function entry(pkg: Installed): string {
  const head = [`${pkg.name} ${pkg.versions.join(', ')}`, `License: ${pkg.license}`]
  if (pkg.homepage) head.push(`Homepage: ${pkg.homepage}`)
  if (!pkg.files.length) {
    return [
      ...head,
      '(the package ships no licence file; this is the licence its package.json declares)'
    ].join('\n')
  }
  const texts = pkg.files.flatMap((file) =>
    pkg.files.length > 1 ? [`--- ${file.name} ---`, file.text] : [file.text]
  )
  return [...head, ...texts].join('\n\n')
}

function notice(): string {
  const header = readFileSync(join(ROOT, 'NOTICE'), 'utf-8').trimEnd()
  const packages = installed()
  console.log(`NOTICE.txt: ${packages.length} packages`)
  return `${header}\n\n\n${packages.map(entry).join(`\n\n${RULE}\n\n`)}\n`
}

/** 构建结束时在界面的输出目录里写下 NOTICE.txt（`--outDir` 指到别处时也跟着走） */
export default function thirdPartyNotice(): Plugin {
  return {
    name: 'aiofox:third-party-notice',
    apply: 'build',
    writeBundle({ dir }) {
      if (dir) writeFileSync(join(dir, 'NOTICE.txt'), notice())
    }
  }
}
