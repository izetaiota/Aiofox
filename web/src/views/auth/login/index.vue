<!-- 登录页面：设了密码（WEB_PASSWORD）才要填表单；只监听本机且没设密码时，进来就自动登录 -->
<template>
  <div class="flex w-full h-screen">
    <LoginLeftView />

    <div class="relative flex-1">
      <AuthTopBar />

      <div class="auth-right-wrap">
        <div class="form">
          <h3 class="title">{{ $t('login.title') }}</h3>
          <p class="sub-title">
            {{ authRequired ? $t('login.subTitle') : checked ? $t('login.noPassword') : '' }}
          </p>

          <ElForm
            v-if="authRequired"
            ref="formRef"
            :model="formData"
            :rules="rules"
            :key="formKey"
            label-position="top"
            class="mt-6"
            @keyup.enter="handleSubmit"
          >
            <ElFormItem prop="username" :label="$t('login.label.username')">
              <ElInput
                class="custom-height"
                v-model.trim="formData.username"
                autocomplete="username"
              />
            </ElFormItem>
            <ElFormItem prop="password" :label="$t('login.label.password')">
              <!-- 密码原样提交：不去空格，WEB_PASSWORD 里有的字符都要能输进去 -->
              <ElInput
                class="custom-height"
                v-model="formData.password"
                type="password"
                autocomplete="current-password"
                show-password
              />
            </ElFormItem>
            <div class="mt-2">
              <ElButton
                class="w-full custom-height"
                type="primary"
                @click="handleSubmit"
                :loading="loading"
                v-ripple
              >
                {{ $t('login.btnText') }}
              </ElButton>
            </div>
          </ElForm>

          <div v-else-if="unreachable" class="entering">
            <ArtSvgIcon icon="ri:plug-line" class="entering-icon text-g-400" />
            <p>{{ $t('login.unreachable') }}</p>
            <ElButton type="primary" plain @click="check">{{ $t('login.retry') }}</ElButton>
          </div>

          <div v-else class="entering" aria-live="polite">
            <ElIcon class="entering-icon is-loading">
              <ArtSvgIcon icon="ri:loader-4-line" />
            </ElIcon>
            <p>{{ $t('login.entering') }}</p>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
  import { useUserStore } from '@/store/modules/user'
  import { useI18n } from 'vue-i18n'
  import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
  import { fetchAuthStatus, fetchLogin } from '@/api/auth'

  defineOptions({ name: 'Login' })

  const { t, locale } = useI18n()
  const userStore = useUserStore()
  const router = useRouter()
  const route = useRoute()

  const formKey = ref(0)

  // 切换语言时重置表单，让校验提示跟着换
  watch(locale, () => {
    formKey.value++
  })

  /** 要不要密码：问过 aiofox web 才知道 */
  const authRequired = ref(false)
  const checked = ref(false)
  const unreachable = ref(false)
  const loading = ref(false)
  const formRef = ref<FormInstance>()

  const formData = reactive({
    username: '',
    password: ''
  })

  const rules = computed<FormRules>(() => ({
    username: [{ required: true, message: t('login.placeholder.username'), trigger: 'blur' }],
    password: [{ required: true, message: t('login.placeholder.password'), trigger: 'blur' }]
  }))

  /** 问要不要密码；不要密码就直接进去 */
  const check = async () => {
    unreachable.value = false
    checked.value = false
    try {
      authRequired.value = (await fetchAuthStatus()).authRequired
      checked.value = true
      if (!authRequired.value) await enter('', '')
    } catch {
      unreachable.value = true
    }
  }

  /** 登录，然后回到登录前想去的页面（没有就回首页） */
  const enter = async (userName: string, password: string) => {
    loading.value = true
    try {
      const { token } = await fetchLogin({ userName, password })
      userStore.setToken(token, token)
      userStore.setLoginStatus(true)
      if (password) ElMessage.success(t('login.success.message'))
      const redirect = route.query.redirect as string
      await router.replace(redirect || '/')
    } finally {
      loading.value = false
    }
  }

  const handleSubmit = async () => {
    const valid = await formRef.value?.validate().catch(() => false)
    if (!valid) return
    // 登录失败的原因（用户名或密码不对等）已由请求封装提示
    await enter(formData.username, formData.password).catch(() => undefined)
  }

  onMounted(check)
</script>

<style scoped>
  @import './style.css';
</style>

<style lang="scss" scoped>
  :deep(.el-form-item__label) {
    padding-bottom: 4px;
    line-height: 24px;
  }

  .entering {
    display: flex;
    flex-direction: column;
    gap: 14px;
    align-items: center;
    padding-top: 48px;
    color: var(--art-gray-600);
    text-align: center;

    .entering-icon {
      font-size: 40px;
    }
  }
</style>
