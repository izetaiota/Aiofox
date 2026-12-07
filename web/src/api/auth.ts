import request from '@/utils/http'

/**
 * 是否需要密码登录（未设 WEB_PASSWORD 时不需要）
 */
export function fetchAuthStatus() {
  return request.get<Api.Auth.AuthStatus>({
    url: '/api/auth/status'
  })
}

/**
 * 登录
 * @param params 登录参数，未设密码时两项留空
 * @returns 令牌
 */
export function fetchLogin(params: Api.Auth.LoginParams) {
  return request.post<Api.Auth.LoginResponse>({
    url: '/api/auth/login',
    params
  })
}

/**
 * 退出登录
 */
export function fetchLogout() {
  return request.post<null>({
    url: '/api/auth/logout',
    showErrorMessage: false
  })
}

/**
 * 获取用户信息
 * @returns 用户信息
 */
export function fetchGetUserInfo() {
  return request.get<Api.Auth.UserInfo>({
    url: '/api/user/info'
  })
}
