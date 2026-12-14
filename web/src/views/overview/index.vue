<!-- 概览：运行中、今日完成、今日失败、今日 item，以及最近的任务 -->
<template>
  <div class="overview-page">
    <!-- 窄屏上按钮折到标题下面，不伸出屏幕 -->
    <div class="flex-cb mb-4 flex-wrap gap-y-3">
      <div class="min-w-0">
        <h2 class="text-g-900 text-xl font-semibold break-all">
          {{ info?.bot_name || $t('aiofox.overview.title') }}
        </h2>
        <!-- 项目路径可以在任何位置换行；版本号不被拆开，放不下就整段换行 -->
        <p class="mt-1 text-g-500 text-sm break-all">
          {{ info?.project }}
          <span v-if="info" class="ml-2 inline-block whitespace-nowrap">
            aiofox {{ info.version }}
          </span>
        </p>
      </div>
      <ElSpace wrap class="ml-auto">
        <ElButton v-ripple @click="router.push({ name: 'SpiderList' })">
          <ArtSvgIcon icon="ri:bug-2-line" class="mr-1" />
          {{ $t('aiofox.overview.runSpider') }}
        </ElButton>
        <ElButton v-ripple type="primary" @click="router.push({ name: 'JobList' })">
          <ArtSvgIcon icon="ri:list-check-3" class="mr-1" />
          {{ $t('aiofox.overview.allJobs') }}
        </ElButton>
      </ElSpace>
    </div>

    <!-- 四张卡片一样高：都是「图标 + 数字 + 一行说明」，多一句少一句都不改变卡片的大小 -->
    <ElRow :gutter="16" class="stat-row">
      <ElCol v-for="card in cards" :key="card.key" :xs="12" :sm="12" :md="6" class="stat-col">
        <ElCard shadow="never" class="stat-card">
          <div class="stat-body flex items-center">
            <div class="stat-icon" :class="card.tone">
              <ArtSvgIcon :icon="card.icon" />
            </div>
            <div class="min-w-0">
              <p class="stat-value">{{ card.value }}</p>
              <!-- 说明只有一行；补充的话在窄卡片上不显示，鼠标悬停仍能看到（见样式里按卡片宽度的规则） -->
              <p class="stat-label" :title="card.note || undefined">
                <span class="stat-name">{{ card.label }}</span>
                <span v-if="card.note" class="stat-note"> · {{ card.note }}</span>
              </p>
            </div>
          </div>
        </ElCard>
      </ElCol>
    </ElRow>

    <ElCard shadow="never" class="recent-card">
      <template #header>
        <div class="flex-cb">
          <span class="font-medium">{{ $t('aiofox.overview.recentJobs') }}</span>
          <ElButton link type="primary" @click="router.push({ name: 'JobList' })">
            {{ $t('aiofox.overview.viewAll') }}
          </ElButton>
        </div>
      </template>

      <ArtTable
        :loading="loading"
        :data="jobs"
        :columns="columns"
        :show-pagination="false"
        :empty-text="$t('aiofox.overview.empty')"
        empty-height="240px"
        row-key="id"
        class="recent-table"
        @row-click="openJob"
      >
        <template #spider="{ row }">
          <span class="font-medium">{{ row.spider }}</span>
          <ArtSvgIcon
            v-if="row.source === 'external'"
            icon="ri:terminal-line"
            class="ml-1 text-g-400"
            :title="$t('aiofox.source.external')"
          />
        </template>
        <template #state="{ row }">
          <ArtJobState :job="row" />
        </template>
        <template #progress="{ row }">
          <span class="tabular-nums">{{ progressText(row.counts) }}</span>
        </template>
        <template #started="{ row }">
          <span class="tabular-nums">{{ formatTime(row.started) }}</span>
        </template>
        <template #duration="{ row }">
          <span class="tabular-nums">{{ durationOf(row) }}</span>
        </template>
      </ArtTable>
    </ElCard>
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n'
  import { fetchJobSummary, fetchJobs, fetchSystemInfo } from '@/api/aiofox'
  import { useVisibleInterval } from '@/hooks/useVisibleInterval'
  import { formatDuration, formatTime, jobSeconds, progressText } from '@/utils/aiofox'
  import type { ColumnOption } from '@/types'

  defineOptions({ name: 'OverviewHome' })

  const { t } = useI18n()
  const router = useRouter()

  const info = ref<Api.Aiofox.SystemInfo | null>(null)
  const summary = ref<Api.Aiofox.JobSummary | null>(null)
  const jobs = ref<Api.Aiofox.Job[]>([])
  const loading = ref(true)
  const now = useNow({ interval: 1000 })

  fetchSystemInfo()
    .then((data) => (info.value = data))
    .catch(() => undefined)

  const refresh = async () => {
    const [counts, page] = await Promise.all([
      fetchJobSummary().catch(() => null),
      fetchJobs({ current: 1, size: 8 }).catch(() => null)
    ])
    if (counts) summary.value = counts
    if (page) jobs.value = page.records
    loading.value = false
  }

  useVisibleInterval(refresh, 3000)

  // 补充的话只在有内容时出现：0 个被停止、0 个页面不值得多说
  const cards = computed(() => {
    const stopped = summary.value?.today.stopped ?? 0
    const pages = summary.value?.pages_today ?? 0
    return [
      {
        key: 'running',
        icon: 'ri:play-circle-line',
        tone: 'is-primary',
        value: summary.value?.running ?? '—',
        label: t('aiofox.overview.running'),
        note: ''
      },
      {
        key: 'finished',
        icon: 'ri:checkbox-circle-line',
        tone: 'is-success',
        value: summary.value?.today.finished ?? '—',
        label: t('aiofox.overview.finishedToday'),
        note: stopped ? t('aiofox.overview.stoppedToday', { n: stopped }) : ''
      },
      {
        key: 'failed',
        icon: 'ri:close-circle-line',
        tone: 'is-danger',
        value: summary.value?.today.failed ?? '—',
        label: t('aiofox.overview.failedToday'),
        note: ''
      },
      {
        key: 'items',
        icon: 'ri:database-2-line',
        tone: 'is-warning',
        value: summary.value?.items_today ?? '—',
        label: t('aiofox.overview.itemsToday'),
        note: pages ? t('aiofox.overview.pagesToday', { n: pages }) : ''
      }
    ]
  })

  const durationOf = (job: Api.Aiofox.Job) =>
    formatDuration(jobSeconds(job, job.state === 'running' ? now.value.getTime() : undefined))

  const columns = computed<ColumnOption[]>(() => [
    { prop: 'spider', label: t('aiofox.job.spider'), minWidth: 160, useSlot: true },
    { prop: 'state', label: t('aiofox.job.state'), width: 150, useSlot: true },
    { prop: 'progress', label: t('aiofox.job.progress'), minWidth: 150, useSlot: true },
    { prop: 'started', label: t('aiofox.job.started'), minWidth: 180, useSlot: true },
    { prop: 'duration', label: t('aiofox.job.duration'), width: 110, useSlot: true }
  ])

  const openJob = (row: Api.Aiofox.Job) =>
    router.push({ name: 'JobDetail', params: { id: row.id } })
</script>

<style scoped lang="scss">
  .stat-row {
    margin-bottom: 16px;
  }

  /* 每一列是一样高的（Element Plus 的行会把同一行的列拉齐），卡片把这一列填满 */
  .stat-col {
    display: flex;
  }

  .stat-card {
    flex: 1;
    min-width: 0;
    margin-bottom: 16px;
    border-radius: 12px;

    /* 卡片有多宽，文件末尾那几条按宽度写的规则就照它来取舍（容器查询） */
    container-type: inline-size;

    :deep(.el-card__body) {
      padding: 18px 20px;
    }
  }

  .stat-body {
    gap: 16px;
  }

  .stat-icon {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: center;
    width: 46px;
    height: 46px;
    font-size: 24px;
    border-radius: 12px;

    &.is-primary {
      color: var(--el-color-primary);
      background: var(--el-color-primary-light-9);
    }

    &.is-success {
      color: var(--el-color-success);
      background: var(--el-color-success-light-9);
    }

    &.is-danger {
      color: var(--el-color-danger);
      background: var(--el-color-danger-light-9);
    }

    &.is-warning {
      color: var(--el-color-warning);
      background: var(--el-color-warning-light-9);
    }
  }

  .stat-value {
    font-size: 26px;
    font-weight: 600;
    line-height: 1.2;
    color: var(--art-gray-900);
  }

  /* 说明只有一行：放不下时省略，卡片不会因为换行而变高 */
  .stat-label {
    margin-top: 2px;
    overflow: hidden;
    font-size: 12px;
    color: var(--art-gray-500);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .recent-card {
    border-radius: 12px;
  }

  .recent-table {
    :deep(.el-table__row) {
      cursor: pointer;
    }
  }

  /* 按卡片的宽度取舍，窄的卡片（小屏幕上的四列、手机）也放得下一行说明：
     放不下补充的话就不显示它；再窄就收紧留白、图标小一点；连说明都放不下时图标让位 */
  @container (width < 256px) {
    .stat-note {
      display: none;
    }
  }

  @container (width < 190px) {
    .stat-card :deep(.el-card__body) {
      padding: 18px 16px;
    }

    .stat-body {
      gap: 12px;
    }

    .stat-icon {
      width: 40px;
      height: 40px;
      font-size: 22px;
    }
  }

  @container (width < 150px) {
    .stat-icon {
      display: none;
    }
  }
</style>
