import { AppRouteRecord } from '@/types/router'

/**
 * 界面的页面：概览、爬虫、任务、关于，各是一个一级菜单（component 指向 views 目录下的文件）。
 * 任务详情不在菜单里（isHide），打开时高亮「任务」；它的路径以 /job 开头，和 /jobs/list 各占一级。
 */
export const aiofoxRoutes: AppRouteRecord[] = [
  {
    name: 'OverviewHome',
    path: '/overview/home',
    component: '/overview/index',
    meta: {
      title: 'menus.overview.title',
      icon: 'ri:dashboard-3-line',
      roles: ['R_SUPER'],
      keepAlive: false,
      fixedTab: true
    }
  },
  {
    name: 'SpiderList',
    path: '/spiders/list',
    component: '/spiders/index',
    meta: {
      title: 'menus.spiders.title',
      icon: 'ri:bug-2-line',
      roles: ['R_SUPER'],
      keepAlive: false
    }
  },
  {
    name: 'JobList',
    path: '/jobs/list',
    component: '/jobs/index',
    meta: {
      title: 'menus.jobs.title',
      icon: 'ri:list-check-3',
      roles: ['R_SUPER'],
      keepAlive: false
    }
  },
  {
    name: 'JobDetail',
    path: '/job/:id',
    component: '/jobs/detail',
    meta: {
      title: 'menus.jobs.detail',
      isHide: true,
      keepAlive: false,
      activePath: '/jobs/list'
    }
  },
  {
    name: 'AboutInfo',
    path: '/about/info',
    component: '/about/index',
    meta: {
      title: 'menus.about.title',
      icon: 'ri:information-line',
      roles: ['R_SUPER'],
      keepAlive: false
    }
  }
]
