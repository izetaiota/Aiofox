<!-- 爬虫：项目里有哪些爬虫、各自最近一次跑得怎样，从这里运行 -->
<template>
  <div class="spiders-page art-full-height">
    <ElCard class="art-table-card">
      <ArtTableHeader v-model:columns="columnChecks" :loading="loading" @refresh="loadSpiders">
        <template #left>
          <ElSpace wrap>
            <span class="font-medium">{{ $t('aiofox.spiders.title') }}</span>
            <span class="text-g-500 text-sm">{{ info?.project }}</span>
            <ElInput
              v-model="spiderName"
              class="run-by-name"
              clearable
              :placeholder="$t('aiofox.spiders.anyName')"
              @keyup.enter="run(spiderName.trim())"
            >
              <template #append>
                <ElButton :disabled="!spiderName.trim()" @click="run(spiderName.trim())">
                  {{ $t('aiofox.spiders.run') }}
                </ElButton>
              </template>
            </ElInput>
          </ElSpace>
        </template>
      </ArtTableHeader>

      <ElAlert
        v-if="spiderError"
        type="error"
        show-icon
        :closable="false"
        class="mb-3"
        :title="$t('aiofox.spiders.error', { error: spiderError })"
      />

      <!-- 项目的设置没让别处启动的爬虫上报到这里：说一声怎么开，或者设置到了哪里 -->
      <ElAlert
        v-if="reporting"
        :type="info?.report_dir ? 'warning' : 'info'"
        show-icon
        :closable="false"
        class="mb-3"
        :title="reporting.title"
        :description="reporting.description"
      />

      <ArtTable
        :loading="loading"
        :data="page"
        :columns="columnChecks"
        :pagination="pagination"
        :empty-text="spiderError ? '' : $t('aiofox.spiders.empty')"
        row-key="name"
        @pagination:size-change="onSizeChange"
        @pagination:current-change="onPageChange"
      >
        <template #name="{ row }">
          <span class="font-medium">{{ row.name }}</span>
        </template>
        <template #lastRun="{ row }">
          <template v-if="row.last">
            <ArtJobState :job="row.last" />
            <span class="ml-2 text-g-500 text-sm tabular-nums">{{
              formatTime(row.last.started)
            }}</span>
          </template>
          <span v-else class="text-g-500">{{ $t('aiofox.spiders.neverRun') }}</span>
        </template>
        <template #progress="{ row }">
          <span class="tabular-nums">{{ row.last ? progressText(row.last.counts) : '—' }}</span>
        </template>
        <template #duration="{ row }">
          <span class="tabular-nums">{{ row.last ? durationOf(row.last) : '—' }}</span>
        </template>
        <template #actions="{ row }">
          <ElButton link type="primary" @click="run(row.name)">
            <ArtSvgIcon icon="ri:play-line" class="mr-0.5" />
            {{ $t('aiofox.spiders.run') }}
          </ElButton>
          <ElButton
            v-if="row.last"
            link
            type="primary"
            @click="router.push({ name: 'JobList', query: { spider: row.name } })"
          >
            {{ $t('aiofox.spiders.jobs') }}
          </ElButton>
        </template>
      </ArtTable>
    </ElCard>

    <RunDialog v-model:visible="runVisible" :spider="spiderToRun" @started="onStarted" />
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n'
  import { fetchJobs, fetchSpiders, fetchSystemInfo } from '@/api/aiofox'
  import { useVisibleInterval } from '@/hooks/useVisibleInterval'
  import { formatDuration, formatTime, jobSeconds, progressText } from '@/utils/aiofox'
  import type { ColumnOption } from '@/types'
  import RunDialog from './run-dialog.vue'

  defineOptions({ name: 'SpiderList' })

  const { t, locale } = useI18n()
  const router = useRouter()

  interface SpiderRow {
    name: string
    /** 这个爬虫最近的一次任务 */
    last: Api.Aiofox.Job | null
  }

  const info = ref<Api.Aiofox.SystemInfo | null>(null)
  const names = ref<string[]>([])
  const spiderError = ref('')
  const latest = ref<Record<string, Api.Aiofox.Job>>({})
  const loading = ref(true)
  const now = useNow({ interval: 1000 })

  const spiderName = ref('')
  const runVisible = ref(false)
  const spiderToRun = ref('')

  const current = ref(1)
  const size = ref(20)

  const buildColumns = (): ColumnOption[] => [
    { prop: 'name', label: t('aiofox.job.spider'), minWidth: 200, useSlot: true },
    { prop: 'lastRun', label: t('aiofox.spiders.lastRun'), minWidth: 300, useSlot: true },
    { prop: 'progress', label: t('aiofox.job.progress'), minWidth: 150, useSlot: true },
    { prop: 'duration', label: t('aiofox.job.duration'), width: 120, useSlot: true },
    { prop: 'actions', label: t('aiofox.job.actions'), width: 170, fixed: 'right', useSlot: true }
  ]

  // 列的显示与否由表头改写，所以是一份可改的副本
  const columnChecks = ref<ColumnOption[]>(buildColumns())
  watch(locale, () => (columnChecks.value = buildColumns()))

  /** 问项目有哪些爬虫（aiofox list），顺带取一次系统信息 */
  const loadSpiders = async () => {
    loading.value = true
    try {
      const [listed, system] = await Promise.all([
        fetchSpiders().catch(() => null),
        info.value ? Promise.resolve(null) : fetchSystemInfo().catch(() => null)
      ])
      if (listed) {
        names.value = listed.spiders
        spiderError.value = listed.error || ''
      }
      if (system) info.value = system
    } finally {
      loading.value = false
    }
  }

  /** 别处启动的爬虫上报不到这里时的提示：WEB_REPORT_DIR 没设，或设成了别的目录 */
  const reporting = computed(() => {
    if (!info.value || info.value.reports_here) return null
    return info.value.report_dir
      ? {
          title: t('aiofox.spiders.report.otherTitle'),
          description: t('aiofox.spiders.report.otherBody', {
            report: info.value.report_dir,
            jobs: info.value.jobs_dir
          })
        }
      : {
          title: t('aiofox.spiders.report.unsetTitle'),
          description: t('aiofox.spiders.report.unsetBody')
        }
  })

  /** 每个爬虫最近的一次任务：从最新的任务里找 */
  const loadJobs = async () => {
    const page = await fetchJobs({ current: 1, size: 100 }).catch(() => null)
    if (!page) return
    const found: Record<string, Api.Aiofox.Job> = {}
    for (const job of page.records) {
      if (!found[job.spider]) found[job.spider] = job
    }
    latest.value = found
  }

  loadSpiders()
  useVisibleInterval(loadJobs, 3000)

  const rows = computed<SpiderRow[]>(() =>
    names.value.map((name) => ({ name, last: latest.value[name] || null }))
  )

  const page = computed(() => {
    const start = (current.value - 1) * size.value
    return rows.value.slice(start, start + size.value)
  })

  const pagination = computed(() => ({
    current: current.value,
    size: size.value,
    total: rows.value.length
  }))

  const onPageChange = (value: number) => (current.value = value)
  const onSizeChange = (value: number) => {
    size.value = value
    current.value = 1
  }

  const durationOf = (job: Api.Aiofox.Job) =>
    formatDuration(jobSeconds(job, job.state === 'running' ? now.value.getTime() : undefined))

  const run = (spider: string) => {
    if (!spider) return
    spiderToRun.value = spider
    runVisible.value = true
  }

  const onStarted = (job: Api.Aiofox.Job, open: boolean) => {
    spiderName.value = ''
    if (open) router.push({ name: 'JobDetail', params: { id: job.id } })
  }

  // 列表里没有的爬虫也能按名字运行，运行过就把它列出来
  watch(spiderToRun, (spider) => {
    if (spider && !names.value.includes(spider)) names.value = [...names.value, spider].sort()
  })
</script>
