<!-- 一个任务最新的 item：每条一行，展开看完整的 JSON -->
<template>
  <div class="job-items">
    <ElTable :data="newest" size="small" stripe :empty-text="$t('aiofox.detail.noItems')">
      <ElTableColumn type="expand" width="40">
        <template #default="{ row }">
          <pre class="item-json">{{ JSON.stringify(row, null, 2) }}</pre>
        </template>
      </ElTableColumn>
      <ElTableColumn
        v-for="key in keys"
        :key="key"
        :prop="key"
        :label="key"
        min-width="160"
        show-overflow-tooltip
      >
        <template #default="{ row }">
          <span class="cell-value">{{ cell(row[key]) }}</span>
        </template>
      </ElTableColumn>
    </ElTable>
  </div>
</template>

<script setup lang="ts">
  defineOptions({ name: 'JobItems' })

  const props = defineProps<{
    /** 最新的 item，旧的在前 */
    items: Record<string, unknown>[]
  }>()

  /** 最多列这么多字段，其余的在展开的 JSON 里看 */
  const MAX_COLUMNS = 8

  /** 最新的在前 */
  const newest = computed(() => [...props.items].reverse())

  /** 列：item 里出现过的字段，按第一次出现的顺序 */
  const keys = computed(() => {
    const found: string[] = []
    for (const item of props.items) {
      for (const key of Object.keys(item)) {
        if (!found.includes(key)) found.push(key)
      }
    }
    return found.slice(0, MAX_COLUMNS)
  })

  const cell = (value: unknown): string => {
    if (value === null || value === undefined) return ''
    return typeof value === 'object' ? JSON.stringify(value) : String(value)
  }
</script>

<style scoped>
  .item-json {
    padding: 8px 12px;
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    user-select: text;
  }

  .cell-value {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
</style>
