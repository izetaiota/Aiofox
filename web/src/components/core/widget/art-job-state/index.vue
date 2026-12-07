<!-- 任务状态标签：状态、停止中、日志里有没有出错 -->
<template>
  <ElTag :type="look.type" effect="light" round class="job-state">
    <span v-if="job.state === 'running' && job.stopping" class="state-dot is-stopping" />
    <span v-else-if="job.state === 'running'" class="state-dot" />
    {{ label }}
    <span v-if="errors" class="error-badge" :title="$t('aiofox.job.errorsInLog', { n: errors })">
      {{ errors }}
    </span>
  </ElTag>
</template>

<script setup lang="ts">
  import { computed } from 'vue'
  import { useI18n } from 'vue-i18n'
  import { JOB_STATE, errorCount } from '@/utils/aiofox'

  defineOptions({ name: 'ArtJobState' })

  const { t } = useI18n()

  const props = defineProps<{
    /** 任务 */
    job: Pick<Api.Aiofox.Job, 'state' | 'stopping' | 'log_counts'>
    /** 只显示状态，不带出错条数 */
    plain?: boolean
  }>()

  const look = computed(() => JOB_STATE[props.job.state] || JOB_STATE.running)

  const label = computed(() =>
    props.job.state === 'running' && props.job.stopping
      ? t('aiofox.state.stopping')
      : t(`aiofox.state.${props.job.state}`)
  )

  const errors = computed(() => (props.plain ? 0 : errorCount(props.job)))
</script>

<style scoped>
  .job-state {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }

  .state-dot {
    width: 6px;
    height: 6px;
    background: currentcolor;
    border-radius: 50%;

    &.is-stopping {
      animation: job-state-blink 1s linear infinite;
    }
  }

  .error-badge {
    padding: 0 5px;
    font-size: 11px;
    font-weight: 600;
    line-height: 16px;
    color: #fff;
    background: var(--el-color-danger);
    border-radius: 8px;
  }

  @keyframes job-state-blink {
    50% {
      opacity: 0.2;
    }
  }
</style>
