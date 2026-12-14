<!-- 任务：项目的抓取任务，最新的在前；运行中的任务每两秒刷新一次 -->
<template>
  <div class="jobs-page art-full-height">
    <ElCard class="art-table-card">
      <ArtTableHeader v-model:columns="columnChecks" :loading="loading" @refresh="refresh">
        <template #left>
          <ElSpace wrap>
            <!-- 空串是「全部状态」这一项，不能被当成没有选中 -->
            <ElSelect
              v-model="filters.state"
              class="state-filter"
              :empty-values="[null, undefined]"
              :placeholder="$t('aiofox.jobs.anyState')"
              @change="reload"
            >
              <ElOption
                v-for="option in stateOptions"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </ElSelect>
            <ElSelect
              v-model="filters.spider"
              class="spider-filter"
              clearable
              filterable
              :placeholder="$t('aiofox.jobs.anySpider')"
              @change="reload"
            >
              <ElOption v-for="name in spiderNames" :key="name" :label="name" :value="name" />
            </ElSelect>
            <ElButton v-ripple :disabled="!endedVisible" @click="clearEnded">
              {{ $t('aiofox.jobs.clearEnded') }}
            </ElButton>
          </ElSpace>
        </template>
      </ArtTableHeader>

      <ArtTable
        :loading="loading"
        :data="jobs"
        :columns="columnChecks"
        :pagination="pagination"
        :empty-text="$t('aiofox.jobs.empty')"
        row-key="id"
        class="jobs-table"
        @row-click="openJob"
        @pagination:size-change="onSizeChange"
        @pagination:current-change="onPageChange"
      >
        <template #spider="{ row }">
          <span class="font-medium">{{ row.spider }}</span>
          <ElTag v-if="row.source === 'external'" size="small" type="info" class="ml-2">
            {{ $t('aiofox.source.external') }}
          </ElTag>
        </template>
        <template #state="{ row }">
          <ArtJobState :job="row" />
        </template>
        <template #progress="{ row }">
          <ElTooltip
            :content="progressDetail(row.counts)"
            placement="top"
            :disabled="!row.counts?.pages"
          >
            <span class="tabular-nums">{{ progressText(row.counts) }}</span>
          </ElTooltip>
        </template>
        <template #started="{ row }">
          <span class="tabular-nums">{{ formatTime(row.started) }}</span>
        </template>
        <template #duration="{ row }">
          <span class="tabular-nums">{{ durationOf(row) }}</span>
        </template>
        <template #actions="{ row }">
          <ElButton link type="primary" @click.stop="openJob(row)">
            {{ $t('aiofox.jobs.detail') }}
          </ElButton>
          <ElButton
            v-if="row.state === 'running'"
            link
            type="warning"
            :disabled="row.stopping"
            @click.stop="stop(row)"
          >
            {{ row.stopping ? $t('aiofox.state.stopping') : $t('aiofox.jobs.stop') }}
          </ElButton>
          <template v-else>
            <ElButton v-if="row.source === 'ui'" link type="primary" @click.stop="rerun(row)">
              {{ $t('aiofox.jobs.rerun') }}
            </ElButton>
            <ElButton link type="danger" @click.stop="remove(row)">
              {{ $t('aiofox.jobs.delete') }}
            </ElButton>
          </template>
        </template>
      </ArtTable>
    </ElCard>
  </div>
</template>

<script setup lang="ts">
  import { ElMessage, ElMessageBox } from 'element-plus'
  import { useI18n } from 'vue-i18n'
  import {
    fetchClearJobs,
    fetchDeleteJob,
    fetchJobs,
    fetchRerunJob,
    fetchSpiders,
    fetchStopJob
  } from '@/api/aiofox'
  import { useVisibleInterval } from '@/hooks/useVisibleInterval'
  import { formatDuration, formatTime, jobSeconds, progressText } from '@/utils/aiofox'
  import type { ColumnOption } from '@/types'

  defineOptions({ name: 'JobList' })

  const { t, locale } = useI18n()
  const router = useRouter()
  const route = useRoute()

  type Job = Api.Aiofox.Job

  const jobs = ref<Job[]>([])
  const total = ref(0)
  const loading = ref(true)
  const current = ref(1)
  const size = ref(20)
  const now = useNow({ interval: 1000 })

  const filters = reactive<{
    state: Api.Aiofox.JobState | ''
    spider: string
  }>({
    state: '',
    spider: (route.query.spider as string) || ''
  })

  const stateOptions = computed(() => [
    { value: '', label: t('aiofox.jobs.anyState') },
    { value: 'running', label: t('aiofox.state.running') },
    { value: 'finished', label: t('aiofox.state.finished') },
    { value: 'failed', label: t('aiofox.state.failed') },
    { value: 'stopped', label: t('aiofox.state.stopped') }
  ])

  /** 筛选用 的爬虫名：项目里的爬虫，加上任务里出现过的 */
  const projectSpiders = ref<string[]>([])
  const spiderNames = computed(() =>
    [...new Set([...projectSpiders.value, ...jobs.value.map((job) => job.spider)])].sort()
  )

  fetchSpiders().then(
    (listed) => (projectSpiders.value = listed.spiders),
    () => undefined
  )

  const buildColumns = (): ColumnOption[] => [
    { prop: 'spider', label: t('aiofox.job.spider'), minWidth: 200, useSlot: true },
    { prop: 'state', label: t('aiofox.job.state'), width: 150, useSlot: true },
    { prop: 'progress', label: t('aiofox.job.progress'), minWidth: 150, useSlot: true },
    { prop: 'started', label: t('aiofox.job.started'), minWidth: 180, useSlot: true },
    { prop: 'duration', label: t('aiofox.job.duration'), width: 110, useSlot: true },
    { prop: 'actions', label: t('aiofox.job.actions'), width: 240, fixed: 'right', useSlot: true }
  ]

  // 列的显示与否由表头改写，所以是一份可改的副本
  const columnChecks = ref<ColumnOption[]>(buildColumns())
  watch(locale, () => (columnChecks.value = buildColumns()))

  const refresh = async () => {
    const page = await fetchJobs({
      current: current.value,
      size: size.value,
      state: filters.state || undefined,
      spider: filters.spider || undefined
    })
    jobs.value = page.records
    total.value = page.total
    // 任务被清理后页码可能越界，退回有内容的一页
    const last = Math.max(1, Math.ceil(page.total / size.value))
    if (current.value > last) {
      current.value = last
      await refresh()
    }
  }

  let initialLoad = true
  const reload = () => {
    current.value = 1
    loading.value = true
    refresh()
      .catch(() => undefined)
      .finally(() => {
        loading.value = false
        initialLoad = false
      })
  }

  // 定时刷新失败（比如网络抖动）不打扰：下一次再看；首次挂载由 useVisibleInterval 立即触发
  useVisibleInterval(() => {
    if (initialLoad) {
      initialLoad = false
      loading.value = true
      return refresh()
        .catch(() => undefined)
        .finally(() => (loading.value = false))
    }
    return refresh().catch(() => undefined)
  }, 2000)

  const pagination = computed(() => ({
    current: current.value,
    size: size.value,
    total: total.value
  }))

  const onPageChange = (value: number) => {
    current.value = value
    refresh().catch(() => undefined)
  }
  const onSizeChange = (value: number) => {
    size.value = value
    onPageChange(1)
  }

  const endedVisible = computed(() => jobs.value.some((job) => job.state !== 'running'))

  const durationOf = (job: Job) =>
    formatDuration(jobSeconds(job, job.state === 'running' ? now.value.getTime() : undefined))

  const progressDetail = (counts: Api.Aiofox.Counts) =>
    t('aiofox.job.progressDetail', {
      pages: counts.pages,
      items: counts.items,
      failed: counts.failed,
      dropped: counts.item_dropped
    })

  const openJob = (job: Job) => router.push({ name: 'JobDetail', params: { id: job.id } })

  const stop = async (job: Job) => {
    try {
      await fetchStopJob(job.id)
      ElMessage.info(t('aiofox.jobs.stopAsked'))
      await refresh()
    } catch {
      // 请求层已统一提示错误
    }
  }

  const rerun = async (job: Job) => {
    try {
      const again = await fetchRerunJob(job.id)
      ElMessage.success(t('aiofox.jobs.started', { id: again.id }))
      await refresh()
    } catch {
      // 请求层已统一提示错误
    }
  }

  const remove = async (job: Job) => {
    try {
      await ElMessageBox.confirm(t('aiofox.jobs.deleteConfirm', { id: job.id }), t('common.tips'), {
        type: 'warning',
        confirmButtonText: t('common.confirm'),
        cancelButtonText: t('common.cancel')
      })
    } catch {
      return
    }
    try {
      await fetchDeleteJob(job.id)
      await refresh()
    } catch {
      // 请求层已统一提示错误
    }
  }

  const clearEnded = async () => {
    try {
      await ElMessageBox.confirm(t('aiofox.jobs.clearConfirm'), t('common.tips'), {
        type: 'warning',
        confirmButtonText: t('common.confirm'),
        cancelButtonText: t('common.cancel')
      })
    } catch {
      return
    }
    try {
      const { deleted } = await fetchClearJobs()
      ElMessage.success(t('aiofox.jobs.cleared', { n: deleted }))
      reload()
    } catch {
      // 请求层已统一提示错误
    }
  }
</script>

<style scoped lang="scss">
  .state-filter {
    width: 9rem;
  }

  .spider-filter {
    width: 12rem;
  }

  .jobs-table {
    :deep(.el-table__row) {
      cursor: pointer;
    }
  }
</style>
