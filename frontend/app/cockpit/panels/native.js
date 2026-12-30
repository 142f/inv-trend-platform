/**
 * 原生数据面板入口：import 即按模块顶层的 registerPanel 副作用完成注册。
 *
 * 拆分：
 * - native/summary.js  今日结论
 * - native/market.js   指数/广度/行情/自选/搜索
 * - native/symbol.js   详情/K线/指标/决策/基本面
 * - native/positions.js 持仓台账/组合风险
 * - native/ops.js      运维健康/事件
 *
 * 内核只依赖 registry；本文件不导出业务状态、不写全局变量。
 */
import "./native/summary.js";
import "./native/market.js";
import "./native/symbol.js";
import "./native/positions.js";
import "./native/ops.js";
