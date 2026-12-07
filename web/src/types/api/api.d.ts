/**
 * API 接口类型定义模块
 *
 * ## 主要功能
 *
 * - 通用类型（分页参数、响应结构等）
 * - 认证类型（登录、用户信息等）
 * - Aiofox 类型（爬虫、抓取任务、系统信息等，对应 aiofox/libs/webui/app.py 的接口）
 *
 * ## 注意事项
 *
 * - 在 .vue 文件使用需要在 eslint.config.mjs 中配置 globals: { Api: 'readonly' }
 * - 使用全局命名空间，无需导入即可使用
 *
 * @module types/api/api
 * @author Art Design Pro Team
 */

declare namespace Api {
  /** 通用类型 */
  namespace Common {
    /** 分页参数 */
    interface PaginationParams {
      /** 当前页码 */
      current: number
      /** 每页条数 */
      size: number
      /** 总条数 */
      total: number
    }

    /** 通用搜索参数 */
    type CommonSearchParams = Pick<PaginationParams, 'current' | 'size'>

    /** 分页响应基础结构 */
    interface PaginatedResponse<T = any> {
      records: T[]
      current: number
      size: number
      total: number
    }
  }

  /** 认证类型 */
  namespace Auth {
    /** 是否需要密码登录；账号是否还是默认的 aiofox / aiofox（是的话登录页可以把它填好） */
    interface AuthStatus {
      authRequired: boolean
      defaultLogin: boolean
    }

    /** 登录参数（未设密码时两项留空即可） */
    interface LoginParams {
      userName: string
      password: string
    }

    /** 登录响应 */
    interface LoginResponse {
      token: string
      refreshToken: string
    }

    /** 用户信息（界面只有一个账号，拥有全部权限） */
    interface UserInfo {
      buttons: string[]
      roles: string[]
      userId: number
      userName: string
      email: string
      avatar?: string
    }
  }

  /** Aiofox 的接口类型 */
  namespace Aiofox {
    /** 系统信息 */
    interface SystemInfo {
      /** aiofox 版本 */
      version: string
      python: string
      platform: string
      /** 项目的 BOT_NAME */
      bot_name: string
      /** 项目的 WEB_REPORT_DIR，空串表示没有设置 */
      report_dir: string
      /** 别处启动的爬虫是否上报到界面读取的任务目录 */
      reports_here: boolean
      /** 是否需要密码登录 */
      auth_required: boolean
      /** 是否只监听本机地址 */
      local: boolean
      /** 界面启动的时刻（UTC，ISO 8601） */
      started: string
      /** 项目目录 */
      project: string
      /** 任务目录 */
      jobs_dir: string
    }

    /** 项目的爬虫 */
    interface Spiders {
      spiders: string[]
      /** 取不到爬虫列表时的原因 */
      error: string | null
    }

    /** 任务状态：运行中 / 正常结束 / 失败 / 被停止 */
    type JobState = 'running' | 'finished' | 'failed' | 'stopped'

    /** 任务来源：界面启动 / 别处启动（终端、cron 等） */
    type JobSource = 'ui' | 'external'

    /** 汇总数字 */
    interface Counts {
      /** 抓到的页面数 */
      pages: number
      /** 产出的 item 数 */
      items: number
      /** 被管道丢弃的 item 数 */
      item_dropped: number
      /** 失败的请求数 */
      failed: number
    }

    /** 一个抓取任务 */
    interface Job {
      id: string
      spider: string
      source: JobSource
      started: string
      state: JobState
      pid: number | null
      ended: string | null
      exit_code: number | null
      /** 传给爬虫的 -a 参数 */
      args: Record<string, string>
      /** 覆盖的 -s 设置 */
      settings: Record<string, string>
      loglevel: string | null
      /** 等价的命令：界面启动的是 aiofox run ...，别处启动的是记录下的命令行 */
      command: string[]
      /** 解释器拿到的命令行参数，别处启动的任务才有 */
      argv: string[]
      cwd: string | null
      counts: Counts
      /** 各日志级别的条数 */
      log_counts: Record<string, number>
      /** 抓取结束的原因（spider_closed 的 reason） */
      reason: string | null
      updated: string | null
      /** 已请求停止，尚未结束 */
      stopping: boolean
    }

    /** 日志的一页 */
    interface LogPage {
      /** 第一行在全部日志里的序号 */
      first: number
      /** 日志总行数 */
      total: number
      lines: string[]
    }

    /** 任务详情 */
    interface JobDetail extends Job {
      /** 任务目录 */
      directory: string
      /** 抓取的最新统计（stats） */
      stats: Record<string, unknown>
      log: LogPage
      /** 最新的 item */
      items: Record<string, unknown>[]
      item_total: number
    }

    /** 任务列表的查询参数 */
    interface JobQuery {
      current: number
      size: number
      state?: JobState
      spider?: string
    }

    type JobPage = Api.Common.PaginatedResponse<Job>

    /** 各状态的任务数（今日按界面所在机器的时区计算） */
    interface JobSummary {
      running: number
      /** 今日结束的任务，按结束后的状态 */
      today: Record<'finished' | 'failed' | 'stopped', number>
      items_today: number
      pages_today: number
    }

    /** 启动一个抓取 */
    interface StartJob {
      spider: string
      args?: Record<string, unknown>
      settings?: Record<string, unknown>
      /** DEBUG / INFO / WARNING / ERROR / CRITICAL，留空用项目设置 */
      loglevel?: string
    }
  }
}
