import { computed, onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
import { fetchJob, fetchJobLog } from '@/api/aiofox'
import { jobSeconds, parseLogLine, type LogLine } from '@/utils/aiofox'

/** 页面里最多留这么多行日志（再早的从下载的日志里看） */
export const MAX_LINES = 2000
/** 留这么多条 item */
export const MAX_ITEMS = 200
/** 点一次「加载更早」取回多少行 */
export const OLDER_LINES = 500

/** 进度图上的一个点：开始后 elapsed 秒时抓到 pages 页、得到 items 条 item */
export interface ProgressPoint {
  elapsed: number
  pages: number
  items: number
}

/** 事件流推来的一份快照里，页面用得着的部分 */
interface Snapshot {
  state?: string
  elapsed?: number
  reason?: string | null
  summary?: Partial<Api.Aiofox.Counts>
  log?: Record<string, number>
  stats?: Record<string, unknown>
}

/** 事件的数据 */
interface StreamData<T> {
  /** 这些是第几条起的（从 0 数） */
  first: number
  /** 一共有多少条 */
  total: number
  lines?: string[]
  items?: T
}

/**
 * 一个任务的全部：详情、实时推送（日志行、item、快照、状态），以及由此记下的进度
 *
 * @param id 任务 ID
 */
export function useJobDetail(id: Ref<string>) {
  const job = ref<Api.Aiofox.JobDetail | null>(null)
  const notFound = ref(false)
  const loading = ref(true)

  const lines = ref<LogLine[]>([])
  /** 日志一共多少行 */
  const logTotal = ref(0)
  /** 还有没有更早的日志没加载 */
  const hasOlder = computed(() => lines.value.length > 0 && lines.value[0].no > 0)
  const loadingOlder = ref(false)

  const items = ref<Record<string, unknown>[]>([])
  /** 一共读到多少条 item */
  let itemTotal = 0

  const stats = ref<Record<string, unknown>>({})
  const samples = ref<ProgressPoint[]>([])
  /** 事件流连着：任务在跑，推送在来 */
  const live = ref(false)

  let stream: EventSource | null = null

  const MAX_SAMPLES = 300
  let maxLines = MAX_LINES

  /** 接上新的日志行；接不上（页面没盯着时服务端留着的那段过去了）就只看结尾 */
  const takeLines = (first: number, texts: string[], total: number) => {
    logTotal.value = total
    const last = lines.value[lines.value.length - 1]
    // 详情和推送的第一次都带着日志的结尾：已有的那些不要再来一遍
    const known = last ? last.no + 1 : 0
    if (first < known) {
      texts = texts.slice(known - first)
      first = known
    }
    if (!texts.length) return
    if (first > known && known > 0) {
      reloadTail()
      return
    }
    lines.value.push(...texts.map((text, index) => parseLogLine(text, first + index)))
    if (lines.value.length > maxLines) lines.value = lines.value.slice(-maxLines)
  }

  const takeItems = (data: StreamData<Record<string, unknown>[]>) => {
    const fresh = (data.items || []).slice(Math.max(0, itemTotal - data.first))
    itemTotal = data.total
    items.value = [...items.value, ...fresh].slice(-MAX_ITEMS)
  }

  /** 记一个进度点；数字和上一个点一样就不记 */
  const record = (counts: Partial<Api.Aiofox.Counts> | undefined, elapsed: number | undefined) => {
    if (!counts) return
    const { pages = 0, items = 0 } = counts
    const previous = samples.value[samples.value.length - 1]
    if (previous && pages === previous.pages && items === previous.items) return
    samples.value.push({ elapsed: elapsed ?? previous?.elapsed ?? 0, pages, items })
    if (samples.value.length > MAX_SAMPLES) samples.value.shift()
  }

  const takeSnapshot = (snapshot: Snapshot) => {
    if (!job.value || !snapshot.summary) return
    job.value.counts = { ...job.value.counts, ...snapshot.summary }
    if (snapshot.log) job.value.log_counts = snapshot.log
    if (snapshot.stats) stats.value = snapshot.stats
    // 约每秒一份快照
    record(snapshot.summary, snapshot.elapsed)
  }

  /** 只看结尾：整份重新取 */
  const reloadTail = async () => {
    const detail = await fetchJob(id.value).catch(() => null)
    if (!detail) return
    lines.value = detail.log.lines.map((text, index) =>
      parseLogLine(text, detail.log.first + index)
    )
    logTotal.value = detail.log.total
  }

  const closeStream = () => {
    stream?.close()
    stream = null
    live.value = false
  }

  const dataOf = (event: Event) => JSON.parse((event as MessageEvent).data)

  const openStream = () => {
    closeStream()
    const source = new EventSource(`/api/jobs/${encodeURIComponent(id.value)}/events`)
    stream = source
    source.onopen = () => (live.value = true)
    source.addEventListener('log', (event) => {
      const data = dataOf(event) as StreamData<string[]>
      takeLines(data.first, data.lines || [], data.total)
    })
    source.addEventListener('items', (event) => takeItems(dataOf(event)))
    source.addEventListener('status', (event) => takeSnapshot(dataOf(event)))
    source.addEventListener('state', (event) => {
      const { state, stopping } = dataOf(event) as { state: Api.Aiofox.JobState; stopping: boolean }
      if (job.value) {
        job.value.state = state
        job.value.stopping = stopping
      }
      // 结束了：流也随之关掉，把最终的样子取回来
      if (state !== 'running') {
        closeStream()
        load(false)
      }
    })
    source.onerror = () => {
      live.value = false
      // 连不上由浏览器重连；任务没了（404）时流会被关掉
      if (source.readyState === EventSource.CLOSED) load(false)
    }
  }

  /** 取任务的详情，在跑的话接着听推送 */
  const load = async (listen: boolean) => {
    const detail = await fetchJob(id.value)
    job.value = detail
    notFound.value = false
    lines.value = detail.log.lines.map((text, index) =>
      parseLogLine(text, detail.log.first + index)
    )
    logTotal.value = detail.log.total
    items.value = detail.items
    itemTotal = detail.item_total
    stats.value = detail.stats
    // 页面打开时（或者任务刚结束时）的样子也记一个点：推送没赶上的数字不至于缺在图上
    record(detail.counts, jobSeconds(detail))
    if (listen && detail.state === 'running') openStream()
  }

  const start = async () => {
    loading.value = true
    closeStream()
    samples.value = []
    try {
      await load(true)
    } catch (error) {
      // 任务不存在，或者已经被删了
      notFound.value = (error as { code?: number }).code === 404
    } finally {
      loading.value = false
    }
  }

  /** 把更早的日志接在前面 */
  const loadOlder = async () => {
    const first = lines.value[0]?.no ?? 0
    if (!first || loadingOlder.value) return
    loadingOlder.value = true
    try {
      const page = await fetchJobLog(id.value, { before: first, limit: OLDER_LINES })
      if (page.lines.length) {
        lines.value = [
          ...page.lines.map((text, index) => parseLogLine(text, page.first + index)),
          ...lines.value
        ]
        maxLines = Math.min(10000, Math.max(maxLines, lines.value.length))
        logTotal.value = page.total
      }
    } catch {
      // 取不到就保持原样
    } finally {
      loadingOlder.value = false
    }
  }

  onMounted(start)
  onBeforeUnmount(closeStream)

  return {
    job,
    notFound,
    loading,
    lines,
    logTotal,
    hasOlder,
    loadingOlder,
    loadOlder,
    items,
    stats,
    samples,
    live,
    reload: start
  }
}
