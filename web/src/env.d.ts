/// <reference types="vite/client" />

declare module 'nprogress'

// 构建时挑出来的图标（build/icons.ts）
declare module 'virtual:aiofox-icons' {
  const collection: {
    prefix: string
    width: number
    height: number
    icons: Record<string, { body: string }>
    aliases?: Record<string, { parent: string }>
  }
  export default collection
}

// 全局变量声明
declare const __APP_VERSION__: string // Aiofox 的版本号（vite.config.ts 读自 aiofox/VERSION）
