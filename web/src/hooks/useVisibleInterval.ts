import { onScopeDispose, watch } from 'vue'
import { useDocumentVisibility, useIntervalFn } from '@vueuse/core'

/**
 * 页面看得见的时候定时做一件事（比如刷新任务列表）：现在做一次，回到页面时马上再做一次
 *
 * @param fn 要做的事；它自己负责出错时提示
 * @param interval 间隔（毫秒）
 * @returns 手动触发同一个动作
 */
export function useVisibleInterval(fn: () => Promise<unknown> | unknown, interval: number) {
  const visibility = useDocumentVisibility()
  // 上一次还没做完就不叠上去
  let busy = false

  const run = async () => {
    if (busy) return
    busy = true
    try {
      await fn()
    } finally {
      busy = false
    }
  }

  const { pause, resume } = useIntervalFn(run, interval, { immediateCallback: false })

  watch(
    visibility,
    (state) => {
      if (state === 'visible') {
        resume()
        run()
      } else {
        pause()
      }
    },
    { immediate: true }
  )

  onScopeDispose(pause)

  return run
}
