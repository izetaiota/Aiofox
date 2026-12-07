<!-- 登录页面：账号默认是 aiofox / aiofox（还是默认时表单里已经填好）；settings.py 里 WEB_PASSWORD
     置空则不设密码，只监听本机时进来就自动登录 -->
<template>
  <div class="login-page">
    <LoginLeftView />

    <div class="login-panel">
      <AuthTopBar />

      <div class="login-card">
        <h1 class="title">{{ $t('login.title') }}</h1>
        <p class="sub-title" aria-live="polite">
          {{ authRequired ? $t('login.subTitle') : checked ? $t('login.noPassword') : '' }}
        </p>

        <ElForm
          v-if="authRequired"
          ref="formRef"
          :model="formData"
          :rules="rules"
          :key="formKey"
          label-position="top"
          class="form"
          @keyup.enter="handleSubmit"
        >
          <ElFormItem prop="username" :label="$t('login.label.username')">
            <ElInput
              v-model.trim="formData.username"
              size="large"
              autocomplete="username"
              :placeholder="$t('login.placeholder.username')"
            >
              <template #prefix>
                <ArtSvgIcon icon="ri:user-3-line" class="input-icon" />
              </template>
            </ElInput>
          </ElFormItem>
          <ElFormItem prop="password" :label="$t('login.label.password')">
            <!-- 密码原样提交：不去空格，WEB_PASSWORD 里有的字符都要能输进去 -->
            <ElInput
              v-model="formData.password"
              type="password"
              size="large"
              autocomplete="current-password"
              show-password
              :placeholder="$t('login.placeholder.password')"
            >
              <template #prefix>
                <ArtSvgIcon icon="ri:lock-password-line" class="input-icon" />
              </template>
            </ElInput>
          </ElFormItem>
          <ElButton
            class="submit"
            type="primary"
            size="large"
            :loading="loading"
            v-ripple
            @click="handleSubmit"
          >
            {{ $t('login.btnText') }}
          </ElButton>
        </ElForm>

        <div v-else-if="unreachable" class="entering">
          <ArtSvgIcon icon="ri:plug-line" class="entering-icon" />
          <p>{{ $t('login.unreachable') }}</p>
          <ElButton type="primary" plain @click="check">{{ $t('login.retry') }}</ElButton>
        </div>

        <div v-else class="entering" aria-live="polite">
          <ElIcon class="entering-icon is-loading">
            <ArtSvgIcon icon="ri:loader-4-line" />
          </ElIcon>
          <p>{{ $t('login.entering') }}</p>
        </div>

        <p v-if="authRequired" class="note" :class="{ 'is-default': defaultLogin }">
          <ArtSvgIcon icon="ri:information-line" class="note-icon" />
          <span>{{ defaultLogin ? $t('login.defaultAccount') : $t('login.notePassword') }}</span>
        </p>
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

  /** aiofox web 默认的账号和密码（WEB_USERNAME、WEB_PASSWORD 的默认值），还是默认时先填进表单 */
  const DEFAULT_ACCOUNT = { userName: 'aiofox', password: 'aiofox' }

  const { t, locale } = useI18n()
  const userStore = useUserStore()
  const router = useRouter()
  const route = useRoute()

  const formKey = ref(0)

  // 切换语言时重置表单，让校验提示跟着换
  watch(locale, () => {
    formKey.value++
  })

  /** 要不要密码、账号是否还是默认的：问过 aiofox web 才知道 */
  const authRequired = ref(false)
  const defaultLogin = ref(false)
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

  /** 问要不要密码；不要密码就直接进去，是默认账号就先填好 */
  const check = async () => {
    unreachable.value = false
    checked.value = false
    try {
      const status = await fetchAuthStatus()
      authRequired.value = status.authRequired
      defaultLogin.value = status.defaultLogin
      checked.value = true
      if (!authRequired.value) {
        await enter('', '')
      } else if (defaultLogin.value) {
        formData.username = DEFAULT_ACCOUNT.userName
        formData.password = DEFAULT_ACCOUNT.password
      }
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
    padding-bottom: 6px;
    font-weight: 500;
    line-height: 22px;
    color: var(--art-gray-700);
  }

  :deep(.el-input__wrapper),
  :deep(.el-button) {
    border-radius: 10px;
  }

  .input-icon {
    color: var(--art-gray-500);
  }

  .entering {
    display: flex;
    flex-direction: column;
    gap: 14px;
    align-items: center;
    padding-top: 40px;
    color: var(--art-gray-600);
    text-align: center;

    .entering-icon {
      font-size: 40px;
    }
  }
</style>
