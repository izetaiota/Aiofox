<!-- 任务详情：它是怎么启动的、跑得怎样，日志和 item 随着抓取实时更新 -->
<template>
  <div v-loading="loading" class="job-detail-page">
    <ElResult v-if="notFound" icon="warning" :title="$t('aiofox.detail.notFound')" :sub-title="id">
      <template #extra>
        <ElButton type="primary" @click="router.push({ name: 'JobList' })">
          {{ $t('aiofox.jobs.backToList') }}
        </ElButton>
      </template>
    </ElResult>

    <template v-else-if="job">
      <div class="detail-head">
        <div class="flex flex-wrap items-center gap-3">
          <ElButton
            link
            :title="$t('aiofox.jobs.backToList')"
            @click="router.push({ name: 'JobList' })"
          >
            <ArtSvgIcon icon="ri:arrow-left-line" class="text-lg" />
          </ElButton>
          <h2 class="text-g-900 text-xl font-semibold">{{ job.spider }}</h2>
          <ArtJobState :job="job" />
          <ElTag v-if="job.source === 'external'" size="small" type="info">
            {{ $t('aiofox.source.external') }}
          </ElTag>
          <span v-if="live" class="live">{{ $t('aiofox.detail.live') }}</span>
        </div>

        <ElSpace wrap>
          <ElButton
            v-if="job.state === 'running'"
            type="warning"
            plain
            :disabled="job.stopping"
            @click="stop"
          >
            <ArtSvgIcon icon="ri:stop-circle-line" class="mr-1" />
            {{ job.stopping ? $t('aiofox.state.stopping') : $t('aiofox.jobs.stop') }}
          </ElButton>
          <ElButton
            v-if="job.state !== 'running' && job.source === 'ui'"
            type="primary"
            plain
            @click="rerun"
          >
            <ArtSvgIcon icon="ri:restart-line" class="mr-1" />
            {{ $t('aiofox.jobs.rerun') }}
          </ElButton>
          <ElButton @click="openDownload(jobLogUrl(job.id))">
            {{ $t('aiofox.detail.downloadLog') }}
          </ElButton>
          <ElButton :disabled="!items.length" @click="openDownload(jobItemsUrl(job.id))">
            {{ $t('aiofox.detail.downloadItems') }}
          </ElButton>
        </ElSpace>
      </div>

      <ElDescriptions :column="2" border size="small" class="mt-4 descriptions">
        <ElDescriptionsItem :label="$t('aiofox.job.started')">
          {{ formatTime(job.started) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.job.duration')">{{ duration }}</ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.detail.pid')">{{
          job.pid ?? '—'
        }}</ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.detail.exitCode')">
          {{ job.state === 'running' ? '—' : (job.exit_code ?? '—') }}
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.detail.reason')" :span="2">
          {{ job.state === 'running' ? '—' : job.reason || '—' }}
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.detail.command')" :span="2">
          <code class="command">{{ command }}</code>
          <ElButton link type="primary" size="small" class="ml-2" @click="copyCommand">
            <ArtSvgIcon icon="ri:file-copy-line" class="mr-0.5" />
            {{ copied ? $t('aiofox.detail.copied') : $t('aiofox.detail.copy') }}
          </ElButton>
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.detail.directory')" :span="2">
          <code class="command">{{ job.directory }}</code>
        </ElDescriptionsItem>
      </ElDescriptions>

      <ElRow :gutter="16" class="mt-4">
        <ElCol :xs="24" :md="9">
          <ElCard shadow="never" class="h-full numbers">
            <div class="grid grid-cols-2 gap-4">
              <div v-for="card in numbers" :key="card.label" class="number">
                <p class="number-value tabular-nums">{{ card.value }}</p>
                <p class="number-label">{{ card.label }}</p>
              </div>
            </div>
            <p v-if="logNote" class="log-note">{{ logNote }}</p>
          </ElCard>
        </ElCol>
        <ElCol :xs="24" :md="15">
          <ElCard shadow="never" class="h-full">
            <template #header>
              <div class="flex-cb">
                <span class="font-medium">{{ $t('aiofox.detail.chart') }}</span>
                <span class="text-g-400 text-xs">
                  {{
                    samples.length < 2
                      ? $t('aiofox.detail.chartEmpty')
                      : $t('aiofox.detail.chartHint')
                  }}
                </span>
              </div>
            </template>
            <ArtLineChart
              :data="chartData"
              :x-axis-data="chartLabels"
              :show-legend="true"
              :show-area-color="true"
              :is-empty="samples.length < 2"
              :height="'16rem'"
            />
          </ElCard>
        </ElCol>
      </ElRow>

      <ElCard shadow="never" class="mt-4">
        <ElTabs v-model="tab">
          <ElTabPane :label="$t('aiofox.detail.log')" name="log" />
          <ElTabPane :label="$t('aiofox.detail.items')" name="items" />
          <ElTabPane :label="$t('aiofox.detail.stats')" name="stats" />
        </ElTabs>
        <JobLog
          v-show="tab === 'log'"
          ref="logRef"
          :lines="lines"
          :total="logTotal"
          :has-older="hasOlder"
          :loading-older="loadingOlder"
          @load-older="loadOlder"
        />
        <JobItems v-if="tab === 'items'" :items="items" />
        <ElTable v-else-if="tab === 'stats'" :data="statRows" size="small" stripe>
          <ElTableColumn prop="key" :label="$t('aiofox.detail.statKey')" min-width="260" />
          <ElTableColumn prop="value" :label="$t('aiofox.detail.statValue')" min-width="200" />
        </ElTable>
      </ElCard>
    </template>
  </div>
</template>

<script setup lang="ts">
  import { ElMessage } from 'element-plus'
  import { useI18n } from 'vue-i18n'
  import { fetchRerunJob, fetchStopJob, jobItemsUrl, jobLogUrl } from '@/api/aiofox'
  import { useJobDetail } from './use-job-detail'
  import {
    copyText,
    formatDuration,
    formatTime,
    jobCommand,
    openDownload,
    useJobDuration
  } from '@/utils/aiofox'
  import JobItems from './job-items.vue'
  import JobLog from './job-log.vue'

  defineOptions({ name: 'JobDetailPage' })

  const { t } = useI18n()
  const route = useRoute()
  const router = useRouter()

  const id = computed(() => String(route.params.id))
  const {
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
    live
  } = useJobDetail(id)

  const tab = ref('log')
  const copied = ref(false)
  const logRef = ref<InstanceType<typeof JobLog>>()

  const duration = useJobDuration(() => job.value)

  // 日志面板在别的标签页后面时没有高度，切回来再跟到底部
  watch(
    () => tab.value,
    async (name) => {
      if (name !== 'log') return
      await nextTick()
      logRef.value?.toBottom()
    }
  )

  const command = computed(() => (job.value ? jobCommand(job.value) : ''))

  const copyCommand = async () => {
    if (!(await copyText(command.value))) {
      ElMessage.warning(t('aiofox.detail.copyFailed'))
      return
    }
    copied.value = true
    setTimeout(() => (copied.value = false), 1500)
  }

  const numbers = computed(() => {
    const counts = job.value?.counts
    return [
      { label: t('aiofox.counts.pages'), value: counts?.pages ?? 0 },
      { label: t('aiofox.counts.items'), value: counts?.items ?? 0 },
      { label: t('aiofox.counts.failed'), value: counts?.failed ?? 0 },
      { label: t('aiofox.counts.item_dropped'), value: counts?.item_dropped ?? 0 }
    ]
  })

  // 日志里的警告和错误，有才写
  const logNote = computed(() => {
    const counts = job.value?.log_counts || {}
    const parts = (['WARNING', 'ERROR', 'CRITICAL'] as const)
      .filter((level) => counts[level])
      .map((level) => `${level} ${counts[level]}`)
    return parts.length ? t('aiofox.detail.logNote', { list: parts.join(' · ') }) : ''
  })

  const chartData = computed(() => [
    { name: t('aiofox.counts.pages'), data: samples.value.map((point) => point.pages) },
    { name: t('aiofox.counts.items'), data: samples.value.map((point) => point.items) }
  ])

  const chartLabels = computed(() => samples.value.map((point) => formatDuration(point.elapsed)))

  const statRows = computed(() =>
    Object.entries(stats.value).map(([key, value]) => ({
      key,
      value: typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value)
    }))
  )

  const stop = async () => {
    if (!job.value) return
    await fetchStopJob(job.value.id)
    ElMessage.info(t('aiofox.jobs.stopAsked'))
  }

  const rerun = async () => {
    if (!job.value) return
    const again = await fetchRerunJob(job.value.id)
    ElMessage.success(t('aiofox.jobs.started', { id: again.id }))
    router.replace({ name: 'JobDetail', params: { id: again.id } })
  }
</script>

<style scoped lang="scss">
  .job-detail-page {
    min-height: 12rem;
  }

  .detail-head {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }

  .live {
    display: inline-flex;
    gap: 5px;
    align-items: center;
    padding: 1px 8px;
    font-size: 12px;
    color: var(--el-color-success);
    background: var(--el-color-success-light-9);
    border-radius: 10px;

    &::before {
      width: 6px;
      height: 6px;
      content: '';
      background: currentcolor;
      border-radius: 50%;
      animation: live-blink 1.2s linear infinite;
    }
  }

  .command {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    user-select: text;
  }

  .descriptions {
    :deep(.el-descriptions__content) {
      overflow-wrap: anywhere;
    }
  }

  .numbers {
    border-radius: 12px;
  }

  .number-value {
    font-size: 24px;
    font-weight: 600;
    line-height: 1.2;
    color: var(--art-gray-900);
  }

  .number-label {
    margin-top: 2px;
    font-size: 12px;
    color: var(--art-gray-500);
  }

  .log-note {
    margin-top: 14px;
    font-size: 12px;
    color: var(--el-color-warning);
  }

  @keyframes live-blink {
    50% {
      opacity: 0.2;
    }
  }
</style>
