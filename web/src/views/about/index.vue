<!-- 关于：这个界面是什么、跑在哪里、任务放在哪，以及它用到的开源项目 -->
<template>
  <div class="about-page">
    <ElCard shadow="never">
      <div class="flex flex-wrap items-center gap-5">
        <img src="@imgs/common/logo.svg" alt="Aiofox" class="logo" />
        <div class="min-w-0">
          <h2 class="text-g-900 text-xl font-semibold">Aiofox Web UI</h2>
          <p class="mt-1 text-g-500 text-sm">{{ $t('aiofox.about.intro') }}</p>
        </div>
        <ElTag v-if="info" size="large" effect="plain" class="ml-auto tabular-nums">
          aiofox {{ info.version }}
        </ElTag>
      </div>
    </ElCard>

    <ElRow :gutter="16" class="mt-4">
      <ElCol :xs="24" :lg="14">
        <ElCard v-loading="loading" shadow="never" class="h-full">
          <template #header>
            <span class="font-medium">{{ $t('aiofox.about.runtime') }}</span>
          </template>
          <ElDescriptions :column="1" border size="small">
            <ElDescriptionsItem :label="$t('aiofox.about.version')">
              {{ info?.version ?? '—' }}
            </ElDescriptionsItem>
            <ElDescriptionsItem :label="$t('aiofox.about.python')">
              {{ info ? `Python ${info.python}` : '—' }}
            </ElDescriptionsItem>
            <ElDescriptionsItem :label="$t('aiofox.about.platform')">
              {{ info?.platform ?? '—' }}
            </ElDescriptionsItem>
            <ElDescriptionsItem :label="$t('aiofox.about.started')">
              {{ formatTime(info?.started) || '—' }}
            </ElDescriptionsItem>
          </ElDescriptions>
        </ElCard>
      </ElCol>

      <ElCol :xs="24" :lg="10">
        <ElCard shadow="never" class="h-full">
          <template #header>
            <span class="font-medium">{{ $t('aiofox.about.access') }}</span>
          </template>
          <ul class="access-list">
            <li>
              <ArtSvgIcon
                :icon="info?.auth_required ? 'ri:lock-line' : 'ri:lock-unlock-line'"
                class="text-lg"
              />
              <div>
                <p class="access-title">
                  {{
                    info?.auth_required
                      ? $t('aiofox.about.login.password')
                      : $t('aiofox.about.login.open')
                  }}
                </p>
                <p class="access-note">
                  {{
                    info?.auth_required
                      ? $t('aiofox.about.login.notePassword')
                      : $t('aiofox.about.login.noteOpen')
                  }}
                </p>
              </div>
            </li>
            <li>
              <ArtSvgIcon
                :icon="info?.local ? 'ri:shield-check-line' : 'ri:global-line'"
                class="text-lg"
              />
              <div>
                <p class="access-title">
                  {{
                    info?.local ? $t('aiofox.about.listen.local') : $t('aiofox.about.listen.public')
                  }}
                </p>
                <p class="access-note">
                  {{
                    info?.local
                      ? $t('aiofox.about.listen.noteLocal')
                      : $t('aiofox.about.listen.notePublic')
                  }}
                </p>
              </div>
            </li>
          </ul>
        </ElCard>
      </ElCol>
    </ElRow>

    <ElCard v-loading="loading" shadow="never" class="mt-4">
      <template #header>
        <span class="font-medium">{{ $t('aiofox.about.projectTitle') }}</span>
      </template>
      <ElDescriptions :column="1" border size="small" class="about-descriptions">
        <ElDescriptionsItem :label="$t('aiofox.about.botName')">
          {{ info?.bot_name || '—' }}
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.about.project')">
          <code class="path">{{ info?.project || '—' }}</code>
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.about.jobsDir')">
          <code class="path">{{ info?.jobs_dir || '—' }}</code>
        </ElDescriptionsItem>
        <ElDescriptionsItem :label="$t('aiofox.about.reportDir')">
          <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <code v-if="info?.report_dir" class="path">{{ info.report_dir }}</code>
            <span v-else class="text-g-400">{{ $t('aiofox.about.notSet') }}</span>
            <!-- 别处启动的爬虫上报到哪里了：没设、就是任务目录、或者设到了别处 -->
            <span v-if="reportNote" class="text-g-500 text-xs">{{ reportNote }}</span>
          </div>
        </ElDescriptionsItem>
      </ElDescriptions>
    </ElCard>

    <ElCard shadow="never" class="mt-4">
      <template #header>
        <span class="font-medium">{{ $t('aiofox.about.links') }}</span>
      </template>
      <ElSpace wrap>
        <ElButton @click="open(WEB_LINKS.DOCS)">
          <ArtSvgIcon icon="ri:book-2-line" class="mr-1" />
          {{ $t('aiofox.about.docs') }}
        </ElButton>
        <ElButton @click="open(WEB_LINKS.GITHUB)">
          <ArtSvgIcon icon="ri:github-line" class="mr-1" />
          {{ $t('aiofox.about.github') }}
        </ElButton>
        <ElButton @click="open(ART_DESIGN_PRO)">
          {{ $t('aiofox.about.artd') }}
        </ElButton>
        <!-- 许可声明随界面一起发布，aiofox web 直接提供它 -->
        <ElButton @click="open('/NOTICE.txt')">
          <ArtSvgIcon icon="ri:scales-3-line" class="mr-1" />
          {{ $t('aiofox.about.notice') }}
        </ElButton>
      </ElSpace>
      <p class="mt-4 text-g-500 text-sm">{{ $t('aiofox.about.openSource') }}</p>
    </ElCard>
  </div>
</template>

<script setup lang="ts">
  import { fetchSystemInfo } from '@/api/aiofox'
  import { WEB_LINKS } from '@/utils/constants'
  import { formatTime } from '@/utils/aiofox'
  import { useI18n } from 'vue-i18n'

  defineOptions({ name: 'AboutInfo' })

  /** 界面基于的开源模板（MIT） */
  const ART_DESIGN_PRO = 'https://artd.pro'

  const { t } = useI18n()
  const info = ref<Api.Aiofox.SystemInfo | null>(null)
  const loading = ref(true)

  /** 别处启动的爬虫上报到不到界面读取的目录 */
  const reportNote = computed(() => {
    if (!info.value) return ''
    if (!info.value.report_dir) return t('aiofox.about.report.unset')
    return info.value.reports_here
      ? t('aiofox.about.report.here')
      : t('aiofox.about.report.elsewhere')
  })

  onMounted(async () => {
    try {
      info.value = await fetchSystemInfo()
    } catch {
      // ignore; fallback info stays rendered
    } finally {
      loading.value = false
    }
  })

  const open = (url: string) => window.open(url, '_blank', 'noopener')
</script>

<style scoped lang="scss">
  .logo {
    width: 72px;
    height: auto;
  }

  .path {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    user-select: text;
  }

  .access-list {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 0;
    margin: 0;
    color: var(--art-gray-700);
    list-style: none;

    li {
      display: flex;
      gap: 10px;
      align-items: flex-start;
    }
  }

  .access-title {
    font-size: 14px;
    color: var(--art-gray-800);
  }

  .access-note {
    margin-top: 2px;
    font-size: 12px;
    color: var(--art-gray-500);
  }
</style>
