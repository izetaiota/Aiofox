<!-- 一个任务的日志：按级别筛选、搜索、自动滚到底部，更早的可以往前加载 -->
<template>
  <div class="job-log">
    <div class="log-toolbar">
      <ElCheckboxGroup v-model="levels" size="small" class="log-levels">
        <ElCheckboxButton
          v-for="level in LOG_LEVELS"
          :key="level"
          :value="level"
          :class="`is-${level.toLowerCase()}`"
        >
          {{ level }}
        </ElCheckboxButton>
      </ElCheckboxGroup>
      <ElInput
        v-model="keyword"
        clearable
        :placeholder="$t('aiofox.detail.search')"
        class="log-search"
      >
        <template #prefix>
          <ArtSvgIcon icon="ri:search-line" />
        </template>
      </ElInput>
      <span class="log-count tabular-nums">{{ shown.length }} / {{ total }}</span>
      <ElSwitch v-model="autoScroll" :active-text="$t('aiofox.detail.autoScroll')" />
    </div>

    <div ref="scroller" class="log-view" @scroll="onScroll">
      <div
        v-for="line in shown"
        :key="line.no"
        class="log-line"
        :class="`is-${line.level.toLowerCase()}`"
      >
        <span class="log-no">{{ line.no + 1 }}</span>
        <span class="log-text">
          <template v-if="line.time">
            <span class="log-time">{{ line.time }}</span>
            <span class="log-name"> [{{ line.name }}] </span>
            <span class="log-level">{{ line.level }}</span>
          </template>
          {{ line.text }}
        </span>
      </div>
      <div v-if="!shown.length" class="log-empty">
        {{ total ? $t('aiofox.detail.noMatch') : $t('aiofox.detail.noLog') }}
      </div>
    </div>

    <div class="log-footer">
      <ElButton
        v-if="hasOlder"
        link
        type="primary"
        :loading="loadingOlder"
        @click="emit('load-older')"
      >
        <ArtSvgIcon icon="ri:arrow-up-line" class="mr-0.5" />
        {{ $t('aiofox.detail.loadOlder') }}
      </ElButton>
      <span v-else-if="total" class="text-g-400 text-xs">{{ $t('aiofox.detail.allLoaded') }}</span>
      <ElButton v-if="!autoScroll" link type="primary" class="ml-auto" @click="toBottom">
        {{ $t('aiofox.detail.toBottom') }}
      </ElButton>
    </div>
  </div>
</template>

<script setup lang="ts">
  import { DEFAULT_SHOWN_LEVELS, LOG_LEVELS, type LogLine } from '@/utils/aiofox'

  defineOptions({ name: 'JobLog' })

  const props = defineProps<{
    /** 日志行，按序号排好 */
    lines: LogLine[]
    /** 日志一共多少行 */
    total: number
    /** 还有更早的没加载 */
    hasOlder: boolean
    loadingOlder: boolean
  }>()

  const emit = defineEmits<{
    (e: 'load-older'): void
  }>()

  /** 一次最多画这么多行，再多页面就卡了 */
  const MAX_RENDERED = 1000
  const MAX_OLDER_BONUS = 5000

  const scroller = ref<HTMLElement>()
  const levels = ref<string[]>([...DEFAULT_SHOWN_LEVELS])
  const keyword = ref('')
  const autoScroll = ref(true)
  const olderBonus = ref(0)

  watch(
    () => props.lines[0]?.no,
    (nextNo, prevNo) => {
      if (nextNo == null || prevNo == null) {
        olderBonus.value = 0
        return
      }
      if (nextNo < prevNo) {
        olderBonus.value = Math.min(MAX_OLDER_BONUS, olderBonus.value + (prevNo - nextNo))
      }
    }
  )

  watch(autoScroll, (enabled) => {
    if (enabled) olderBonus.value = 0
  })

  const shown = computed(() => {
    const needle = keyword.value.trim().toLowerCase()
    const matching = props.lines.filter(
      (line) =>
        levels.value.includes(line.level) && (!needle || line.text.toLowerCase().includes(needle))
    )
    const limit = MAX_RENDERED + olderBonus.value
    return matching.length > limit ? matching.slice(-limit) : matching
  })

  const isAtBottom = () => {
    const el = scroller.value
    return !!el && el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  const toBottom = () => {
    autoScroll.value = true
    const el = scroller.value
    if (el) el.scrollTop = el.scrollHeight
  }

  // 往上翻就不再跟着滚，翻回底部再接着跟
  const onScroll = () => {
    autoScroll.value = isAtBottom()
  }

  // 新行来了跟到底部；往前加载了更早的行，看得位置不动
  watch(
    () => [props.lines[0]?.no, props.lines[props.lines.length - 1]?.no],
    async (now, before) => {
      const el = scroller.value
      if (!el || !before) return
      const { scrollTop, scrollHeight } = el
      await nextTick()
      if (now[0] !== before[0] && now[1] === before[1]) {
        el.scrollTop = scrollTop + (el.scrollHeight - scrollHeight)
      } else if (autoScroll.value) {
        el.scrollTop = el.scrollHeight
      }
    }
  )

  onMounted(() => toBottom())

  // 从别的标签页切回来时，接着跟到底部
  defineExpose({ toBottom })
</script>

<style scoped lang="scss">
  .job-log {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .log-toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;

    .log-search {
      width: 14rem;
    }

    .log-count,
    .log-levels {
      font-size: 12px;
      color: var(--art-gray-500);
    }

    .log-levels :deep(.el-checkbox-button__inner) {
      padding: 5px 9px;
      font-size: 12px;
    }
  }

  .log-view {
    height: 26rem;
    max-height: 60vh;
    padding: 8px 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    // --art-gray-* 在暗色主题下整个反过来，所以两种主题用同一个变量
    background: var(--art-gray-100);
    border: 1px solid var(--art-gray-200);
    border-radius: 8px;
  }

  .log-line {
    display: flex;
    gap: 10px;
    padding: 0 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;

    &:hover {
      background: color-mix(in srgb, var(--el-color-primary) 8%, transparent);
    }

    &.is-error,
    &.is-critical {
      color: var(--el-color-danger);
      background: color-mix(in srgb, var(--el-color-danger) 7%, transparent);
    }

    &.is-warning {
      color: var(--el-color-warning);
    }

    &.is-success {
      color: var(--el-color-success);
    }

    &.is-trace,
    &.is-debug {
      color: var(--art-gray-500);
    }
  }

  .log-no {
    flex-shrink: 0;
    width: 3.5rem;
    color: var(--art-gray-400);
    text-align: right;
    user-select: none;
  }

  .log-text {
    min-width: 0;

    .log-time,
    .log-name {
      color: var(--art-gray-400);
    }

    .log-level {
      padding: 0 4px;
      font-weight: 600;
    }
  }

  .log-empty {
    padding: 32px;
    color: var(--art-gray-400);
    text-align: center;
  }

  .log-footer {
    display: flex;
    gap: 12px;
    align-items: center;
    min-height: 28px;
  }
</style>
