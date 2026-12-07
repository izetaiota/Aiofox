import { AppRouteRecordRaw } from '@/utils/router'

/**
 * 静态路由（不需要登录就能访问的路由）
 *
 * isHideTab: true 表示不在标签页中显示
 *
 * 注意：
 * 1、path、name 不要和动态路由冲突，否则会导致路由冲突无法访问
 * 2、其它页面在 modules/index.ts 里，登录后才注册
 */
export const staticRoutes: AppRouteRecordRaw[] = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('@views/auth/login/index.vue'),
    meta: { title: 'menus.login.title', isHideTab: true }
  },
  {
    path: '/403',
    name: 'Exception403',
    component: () => import('@views/exception/403/index.vue'),
    meta: { title: '403', isHideTab: true }
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'Exception404',
    component: () => import('@views/exception/404/index.vue'),
    meta: { title: '404', isHideTab: true }
  },
  {
    path: '/500',
    name: 'Exception500',
    component: () => import('@views/exception/500/index.vue'),
    meta: { title: '500', isHideTab: true }
  }
]
