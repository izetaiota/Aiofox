/**
 * Aiofox 界面的小工具：时间与用时的写法、任务状态的外观、日志行的解析、命令行的拼装
 *
 * @module utils/aiofox
 */
import { computed } from 'vue'
import { useNow } from '@vueuse/core'

type Job = Api.Aiofox.Job
type JobState = Api.Aiofox.JobState

/** 日志行的各部分：时间、来源（logger 名）、级别、正文 */
export interface LogLine {
  /** 在全部日志里的序号 */
  no: number
  time: string
  name: string
  level: string
  text: string
}

/** aiofox 的日志格式：时间 [来源] 图标 级别: 正文（图标是 Unicode，占位宽松一些） */
const LOG_LINE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[([^\]]*)\] (?:\S+ )?(TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)\s*: ?(.*)$/

/** 日志级别从低到高，级别筛选按它排 */
export const LOG_LEVELS = ['TRACE', 'DEBUG', 'INFO', 'SUCCESS', 'WARNING', 'ERROR', 'CRITICAL']

/** 记录进度时最低的级别：再低的只有调试时才看 */
export const DEFAULT_SHOWN_LEVELS = ['INFO', 'SUCCESS', 'WARNING', 'ERROR', 'CRITICAL']

/**
 * 解析一行日志；不是 aiofox 记的行（比如 print 的输出）当作 INFO，原样显示
 */
export function parseLogLine(line: string, no: number): LogLine {
  const match = LOG_LINE.exec(line)
  if (!match) return { no, time: '', name: '', level: 'INFO', text: line }
  return { no, time: match[1], name: match[2], level: match[3], text: match[4] }
}

/**
 * 时刻的本地写法：2026-12-07 12:34:56；没有就是空串
 */
export function formatTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/**
 * 只写时刻：12:34:56
 */
export function formatClock(iso: string | null | undefined): string {
  return formatTime(iso).slice(11)
}

/**
 * 用时的写法：12.3s、05:07、1:02:03
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return ''
  if (seconds < 0) seconds = 0
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  const pad = (n: number) => String(n).padStart(2, '0')
  const whole = Math.floor(seconds)
  const h = Math.floor(whole / 3600)
  const m = Math.floor((whole % 3600) / 60)
  const s = whole % 60
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

/**
 * 一个任务到目前用了多少秒
 */
export function jobSeconds(job: Pick<Job, 'started' | 'ended'>, now = Date.now()): number {
  const started = new Date(job.started).getTime()
  if (Number.isNaN(started)) return 0
  const ended = job.ended ? new Date(job.ended).getTime() : now
  return Number.isNaN(ended) ? 0 : (ended - started) / 1000
}

/**
 * 任务用了多久；还在跑的每秒都在长
 */
export function useJobDuration(job: () => Pick<Job, 'started' | 'ended' | 'state'> | null) {
  const now = useNow({ interval: 1000 })
  return computed(() => {
    const current = job()
    if (!current) return ''
    return formatDuration(
      jobSeconds(current, current.state === 'running' ? now.value.getTime() : undefined)
    )
  })
}

/** 任务状态的标签外观 */
export const JOB_STATE: Record<JobState, { type: 'primary' | 'success' | 'warning' | 'danger' }> = {
  running: { type: 'primary' },
  finished: { type: 'success' },
  stopped: { type: 'warning' },
  failed: { type: 'danger' }
}

/**
 * 一个任务里 ERROR 和 CRITICAL 的条数，看日志里有没有出错
 */
export function errorCount(job: Pick<Job, 'log_counts'>): number {
  return (job.log_counts?.ERROR || 0) + (job.log_counts?.CRITICAL || 0)
}

/** 不加引号也原样传过去的字符，与 Python 的 shlex.quote 一致；& ? [ ] 会被 shell 另作解释，不在其中 */
const SAFE_WORD = /^[\w@%+=:,./-]+$/

/**
 * 命令行里一个参数的写法：有空格或引号的加引号
 */
export function shellWord(word: string): string {
  return SAFE_WORD.test(word) ? word : `'${word.replace(/'/g, `'\\''`)}'`
}

/**
 * 等价的命令：界面启动的是 aiofox run ...，别处启动的是记录下的命令行
 */
export function jobCommand(job: Pick<Job, 'command' | 'argv' | 'spider'>): string {
  if (job.command?.length) return job.command.map(shellWord).join(' ')
  if (job.argv?.length) return ['aiofox', ...job.argv].map(shellWord).join(' ')
  return `aiofox run ${shellWord(job.spider)}`
}

/**
 * 跑了多少：页面数 / item 数，外加失败和丢弃（有才写）
 */
export function progressText(counts: Api.Aiofox.Counts | undefined): string {
  if (!counts) return '0 / 0'
  const extra = [counts.failed, counts.item_dropped].filter((n) => n > 0)
  const text = `${counts.pages ?? 0} / ${counts.items ?? 0}`
  return extra.length ? `${text} (-${extra.join(' -')})` : text
}

/**
 * 下载地址：带着登录的 Cookie 直接打开
 */
export function openDownload(url: string): void {
  window.open(url, '_blank', 'noopener')
}

/**
 * 把文字复制到剪贴板；复制不了（比如不是安全上下文）就告诉调用方
 */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}
