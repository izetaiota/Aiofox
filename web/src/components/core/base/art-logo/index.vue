<!-- 系统标志：Aiofox 的 A -->
<template>
  <div class="flex-cc">
    <img :style="logoStyle" src="@imgs/common/logo.svg" alt="Aiofox" class="h-auto" />
  </div>
</template>

<script setup lang="ts">
  defineOptions({ name: 'ArtLogo' })

  interface Props {
    /** logo 宽度（px） */
    size?: number | string
  }

  const props = withDefaults(defineProps<Props>(), {
    size: 36
  })

  const logoStyle = computed(() => ({ width: `${props.size}px` }))
</script>
