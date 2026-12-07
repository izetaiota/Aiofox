import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'
import fs from 'fs'
import { fileURLToPath } from 'url'
import Components from 'unplugin-vue-components/vite'
import AutoImport from 'unplugin-auto-import/vite'
import ElementPlus from 'unplugin-element-plus/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import tailwindcss from '@tailwindcss/vite'
import VueI18nPlugin from '@intlify/unplugin-vue-i18n/vite'
import bundledIcons from './build/icons'
import thirdPartyNotice from './build/notice'

// pnpm build 把界面直接写进 aiofox 包里，aiofox web 从这里提供它
const STATIC_DIR = fileURLToPath(new URL('../aiofox/libs/webui/static', import.meta.url))
// 版本号只写在一个地方：界面显示的是它被打进的那个 aiofox 的版本
const AIOFOX_VERSION = fs
  .readFileSync(fileURLToPath(new URL('../aiofox/VERSION', import.meta.url)), 'utf-8')
  .trim()

export default ({ mode }: { mode: string }) => {
  const root = process.cwd()
  const env = loadEnv(mode, root)
  const { VITE_PORT, VITE_BASE_URL, VITE_API_URL, VITE_API_PROXY_URL } = env

  console.log(`API_URL = ${VITE_API_URL}, Aiofox ${AIOFOX_VERSION}`)

  return defineConfig({
    define: {
      __APP_VERSION__: JSON.stringify(AIOFOX_VERSION),
      // vue-i18n 9 默认在运行时用 new Function 把文案编译成函数，界面的 CSP 不允许；
      // 打开 JIT 模式后它直接执行构建时预编译好的语法树
      __INTLIFY_JIT_COMPILATION__: true
    },
    base: VITE_BASE_URL,
    server: {
      port: Number(VITE_PORT),
      // aiofox web 开发时用它下面的页面；构建好的由它直接提供
      proxy: {
        '/api': {
          target: VITE_API_PROXY_URL,
          changeOrigin: true
        }
      },
      host: true
    },
    // 路径别名
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
        '@views': resolvePath('src/views'),
        '@imgs': resolvePath('src/assets/images'),
        '@icons': resolvePath('src/assets/icons'),
        '@utils': resolvePath('src/utils'),
        '@stores': resolvePath('src/store'),
        '@styles': resolvePath('src/assets/styles')
      }
    },
    build: {
      target: 'es2015',
      outDir: STATIC_DIR,
      emptyOutDir: true,
      chunkSizeWarningLimit: 2000,
      minify: 'terser',
      terserOptions: {
        compress: {
          // 生产环境去掉 console.log 和 console.debug；warn 和 error 留着，出了错在控制台里看得到原因
          pure_funcs: ['console.log', 'console.debug', 'console.info'],
          // 生产环境去除 debugger
          drop_debugger: true
        }
      },
      dynamicImportVarsOptions: {
        warnOnError: true,
        exclude: [],
        include: ['src/views/**/*.vue']
      }
    },
    plugins: [
      vue(),
      tailwindcss(),
      // 界面用的图标打进包里，不从 CDN 取
      bundledIcons(),
      // 界面用到的开源包的许可声明和界面放在一起
      thirdPartyNotice(STATIC_DIR),
      // 文案在构建时编译好：界面不允许 eval（CSP），vue-i18n 就不必在运行时用 new Function 编译它们
      VueI18nPlugin({
        include: [fileURLToPath(new URL('./src/locales/langs/**', import.meta.url))],
        dropMessageCompiler: true,
        strictMessage: false,
        escapeHtml: false
      }),
      // 自动按需导入 API
      AutoImport({
        imports: ['vue', 'vue-router', 'pinia', '@vueuse/core'],
        dts: 'src/types/import/auto-imports.d.ts',
        resolvers: [ElementPlusResolver()],
        eslintrc: {
          enabled: true,
          filepath: './.auto-import.json',
          globalsPropValue: true
        }
      }),
      // 自动按需导入组件
      Components({
        dts: 'src/types/import/components.d.ts',
        resolvers: [ElementPlusResolver()]
      }),
      // 按需定制主题配置
      ElementPlus({
        useSource: true
      })
    ],
    // 依赖预构建：避免运行时重复请求与转换，提升首次加载速度
    optimizeDeps: {
      include: [
        'echarts/core',
        'echarts/charts',
        'echarts/components',
        'echarts/renderers',
        'element-plus/es',
        'element-plus/es/components/*/style/css',
        'element-plus/es/components/*/style/index'
      ]
    },
    css: {
      preprocessorOptions: {
        // sass variable and mixin
        scss: {
          additionalData: `
            @use "@styles/core/el-light.scss" as *;
            @use "@styles/core/mixin.scss" as *;
          `
        }
      },
      postcss: {
        plugins: [
          {
            postcssPlugin: 'internal:charset-removal',
            AtRule: {
              charset: (atRule) => {
                if (atRule.name === 'charset') {
                  atRule.remove()
                }
              }
            }
          }
        ]
      }
    }
  })
}

function resolvePath(paths: string) {
  return path.resolve(__dirname, paths)
}
