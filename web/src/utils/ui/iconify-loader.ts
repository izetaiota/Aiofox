/**
 * 离线图标加载器
 *
 * 用于在内网环境下支持 Iconify 图标的离线加载。
 * 界面用到的图标在构建时打进了包里（见 build/icons.ts），这里注册一下，
 * 运行时不再从 CDN 取图标。
 *
 * @module utils/ui/iconify-loader
 * @author Art Design Pro Team
 */

import { addCollection } from '@iconify/vue/offline'
import collection from 'virtual:aiofox-icons'

addCollection(collection)
