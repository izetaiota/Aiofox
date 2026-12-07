import { AppRouteRecord } from '@/types/router'
import { aiofoxRoutes } from './aiofox'

/**
 * 需要登录才能访问的页面，菜单也由此生成；
 * 登录页与异常页在 staticRoutes.ts 里，不需要登录
 */
export const routeModules: AppRouteRecord[] = aiofoxRoutes
