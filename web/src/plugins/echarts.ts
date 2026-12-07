/**
 * ECharts 插件配置
 *
 * 按需导入 ECharts 图表和组件，减小打包体积。
 * 只注册项目中实际使用的图表类型和组件：界面里只有折线图。
 *
 * @module plugins/echarts
 * @author Art Design Pro Team
 */

// ECharts 按需导入配置
import * as echarts from 'echarts/core'

// 导入图表类型
import { LineChart } from 'echarts/charts'

// 导入组件
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'

// 导入渲染器
import { CanvasRenderer } from 'echarts/renderers'

// 注册必要的组件
echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

// 导出 echarts 实例和类型
export { echarts }
export type { EChartsOption } from 'echarts'

// 导出常用的图形工具
export const graphic = echarts.graphic
