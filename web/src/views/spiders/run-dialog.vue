<!-- 运行爬虫的对话框：-a 参数、-s 设置、日志级别，下面是等价的命令 -->
<template>
  <ElDialog
    v-model="visible"
    :title="$t('aiofox.spiders.runTitle', { spider })"
    width="640px"
    :close-on-click-modal="false"
    @open="reset"
  >
    <ElForm label-position="top" @submit.prevent>
      <ElFormItem :label="$t('aiofox.spiders.logLevel')">
        <!-- 空串是「项目默认」这一项，不能被当成没有选中 -->
        <ElSelect v-model="loglevel" class="w-full" :empty-values="[null, undefined]">
          <ElOption
            v-for="level in levels"
            :key="level.value"
            :label="level.label"
            :value="level.value"
          />
        </ElSelect>
      </ElFormItem>

      <ElFormItem v-for="group in groups" :key="group.key" :label="group.label">
        <div class="pairs">
          <div v-for="(row, index) in group.rows" :key="row.key" class="pair">
            <ElInput
              v-model="row.name"
              class="mono"
              :placeholder="$t('aiofox.spiders.name')"
              @keyup.enter="submit(false)"
            />
            <span class="pair-eq">=</span>
            <ElInput
              v-model="row.value"
              class="mono"
              :placeholder="$t('aiofox.spiders.value')"
              @keyup.enter="submit(false)"
            />
            <ElButton
              link
              type="danger"
              :disabled="group.rows.length === 1"
              :title="$t('aiofox.spiders.removeRow')"
              @click="group.rows.splice(index, 1)"
            >
              <ArtSvgIcon icon="ri:delete-bin-7-line" />
            </ElButton>
          </div>
          <ElButton link type="primary" size="small" @click="group.rows.push(newRow())">
            + {{ $t('aiofox.spiders.addRow') }}
          </ElButton>
        </div>
      </ElFormItem>
    </ElForm>

    <div class="command">
      <span class="command-label">{{ $t('aiofox.spiders.command') }}</span>
      <code>{{ command }}</code>
    </div>

    <template #footer>
      <ElButton @click="visible = false">{{ $t('common.cancel') }}</ElButton>
      <ElButton :loading="starting" @click="submit(false)">
        {{ $t('aiofox.spiders.start') }}
      </ElButton>
      <ElButton type="primary" :loading="starting" @click="submit(true)">
        {{ $t('aiofox.spiders.startAndOpen') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<script setup lang="ts">
  import { ElMessage } from 'element-plus'
  import { useI18n } from 'vue-i18n'
  import { fetchStartJob } from '@/api/aiofox'
  import { LOG_LEVELS, shellWord } from '@/utils/aiofox'

  defineOptions({ name: 'SpiderRunDialog' })

  const props = defineProps<{
    /** 要运行的爬虫 */
    spider: string
  }>()

  const emit = defineEmits<{
    (e: 'started', job: Api.Aiofox.Job, open: boolean): void
  }>()

  const visible = defineModel<boolean>('visible', { default: false })

  const { t } = useI18n()

  interface PairRow {
    key: number
    name: string
    value: string
  }

  let nextKey = 1
  const newRow = (): PairRow => ({ key: nextKey++, name: '', value: '' })

  const loglevel = ref('')
  const args = ref<PairRow[]>([newRow()])
  const settings = ref<PairRow[]>([newRow()])
  const starting = ref(false)

  const levels = computed(() => [
    { value: '', label: t('aiofox.spiders.logLevelDefault') },
    ...LOG_LEVELS.filter((level) => level !== 'TRACE' && level !== 'SUCCESS').map((level) => ({
      value: level,
      label: level
    }))
  ])

  const groups = computed(() => [
    { key: 'args', label: t('aiofox.spiders.spiderArgs'), rows: args.value },
    { key: 'settings', label: t('aiofox.spiders.settings'), rows: settings.value }
  ])

  /** 每次打开都是空的：上一次的参数不该悄悄带进下一次 */
  const reset = () => {
    args.value = [newRow()]
    settings.value = [newRow()]
    loglevel.value = ''
  }

  /** 名称写得不合法的行：和命令行一样只认字母、数字、下划线开头 */
  const badRows = computed(() =>
    [...args.value, ...settings.value].filter((row) => {
      const name = row.name.trim()
      return Boolean(name) && !/^[A-Za-z_][A-Za-z0-9_.-]*$/.test(name)
    })
  )

  const toPairs = (rows: PairRow[]) =>
    Object.fromEntries(
      rows.filter((row) => row.name.trim()).map((row) => [row.name.trim(), row.value])
    )

  const command = computed(() => {
    const words = ['aiofox', 'run', shellWord(props.spider)]
    const add = (option: string, pairs: Record<string, string>) => {
      for (const [name, value] of Object.entries(pairs))
        words.push(option, shellWord(`${name}=${value}`))
    }
    add('-a', toPairs(args.value))
    add('-s', toPairs(settings.value))
    if (loglevel.value) words.push('-L', loglevel.value)
    return words.join(' ')
  })

  const submit = async (open: boolean) => {
    if (badRows.value.length) {
      ElMessage.warning(t('aiofox.spiders.badName', { name: badRows.value[0].name }))
      return
    }
    starting.value = true
    try {
      const job = await fetchStartJob({
        spider: props.spider,
        args: toPairs(args.value),
        settings: toPairs(settings.value),
        loglevel: loglevel.value || undefined
      })
      ElMessage.success(t('aiofox.spiders.started', { id: job.id }))
      visible.value = false
      emit('started', job, open)
    } catch {
      // 原因已由请求封装提示，对话框留着让人改
    } finally {
      starting.value = false
    }
  }
</script>

<style scoped lang="scss">
  .pairs {
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: 100%;
  }

  .pair {
    display: flex;
    gap: 8px;
    align-items: center;

    .mono {
      flex: 1;
    }
  }

  .pair-eq {
    color: var(--art-gray-400);
  }

  .command {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 10px 12px;
    font-size: 13px;
    background: var(--art-gray-100);
    border-radius: 8px;

    .command-label {
      flex-shrink: 0;
      color: var(--art-gray-500);
    }

    code {
      font-family: var(
        --art-font-family-mono,
        ui-monospace,
        SFMono-Regular,
        Menlo,
        Consolas,
        monospace
      );
      word-break: break-all;
      user-select: text;
    }
  }

  :deep(.mono .el-input__inner) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
</style>
