import request from '@/utils/http'

/** 任务接口的根路径 */
export const JOBS_API = '/api/jobs'

/**
 * 系统信息：版本、项目、任务目录……
 */
export function fetchSystemInfo() {
  return request.get<Api.Aiofox.SystemInfo>({
    url: '/api/system/info'
  })
}

/**
 * 项目的爬虫列表（要另起一个 aiofox 进程去问，可能慢一些）
 */
export function fetchSpiders() {
  return request.get<Api.Aiofox.Spiders>({
    url: '/api/spiders',
    timeout: 60000
  })
}

/**
 * 任务列表的一页，最新的在前
 * @param params 页码、每页条数、按状态和爬虫筛选
 */
export function fetchJobs(params: Api.Aiofox.JobQuery) {
  return request.get<Api.Aiofox.JobPage>({
    url: JOBS_API,
    params
  })
}

/**
 * 各状态的任务数
 */
export function fetchJobSummary() {
  return request.get<Api.Aiofox.JobSummary>({
    url: `${JOBS_API}/summary`
  })
}

/**
 * 任务详情
 * @param id 任务 ID
 */
export function fetchJob(id: string) {
  return request.get<Api.Aiofox.JobDetail>({
    url: `${JOBS_API}/${encodeURIComponent(id)}`
  })
}

/**
 * 启动一个抓取
 * @param data 爬虫名、-a 参数、-s 设置、日志级别
 * @returns 新任务
 */
export function fetchStartJob(data: Api.Aiofox.StartJob) {
  return request.post<Api.Aiofox.Job>({
    url: JOBS_API,
    params: data
  })
}

/**
 * 停止任务：抓取按 Ctrl+C 的方式收尾
 * @param id 任务 ID
 */
export function fetchStopJob(id: string) {
  return request.post<Api.Aiofox.Job>({
    url: `${JOBS_API}/${encodeURIComponent(id)}/stop`
  })
}

/**
 * 以相同的参数再跑一次
 * @param id 任务 ID
 * @returns 新任务
 */
export function fetchRerunJob(id: string) {
  return request.post<Api.Aiofox.Job>({
    url: `${JOBS_API}/${encodeURIComponent(id)}/rerun`
  })
}

/**
 * 删除一个已结束的任务
 * @param id 任务 ID
 */
export function fetchDeleteJob(id: string) {
  return request.del<{ deleted: string }>({
    url: `${JOBS_API}/${encodeURIComponent(id)}`
  })
}

/**
 * 删除全部已结束的任务
 * @returns 删除的个数
 */
export function fetchClearJobs() {
  return request.del<{ deleted: number }>({
    url: JOBS_API
  })
}

/**
 * 日志的一页
 * @param id 任务 ID
 * @param params limit 条数；before 为则取这一行之前的
 */
export function fetchJobLog(id: string, params: { limit?: number; before?: number }) {
  return request.get<Api.Aiofox.LogPage>({
    url: `${JOBS_API}/${encodeURIComponent(id)}/log`,
    params
  })
}

/**
 * 下载整个日志（浏览器直接访问，登录凭 Cookie）
 * @param id 任务 ID
 */
export function jobLogUrl(id: string) {
  return `${JOBS_API}/${encodeURIComponent(id)}/log/download`
}

/**
 * 下载最新的 item（JSON Lines）
 * @param id 任务 ID
 */
export function jobItemsUrl(id: string) {
  return `${JOBS_API}/${encodeURIComponent(id)}/items/download`
}
