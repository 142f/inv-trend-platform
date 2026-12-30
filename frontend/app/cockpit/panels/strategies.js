/**
 * 策略面板注册：import 本文件即把 5 个策略面板注册进内核。
 *
 * 4 个服务端策略（mode:"server"）：元数据懒加载自 GET /api/strategies，
 * 求值统一走 remoteEvaluator → ctx.api.strategyEvaluate；
 * 1 个客户端示例（mode:"client"）：元数据内置（EXAMPLE_META），
 * 求值在前端完成（createVolTargetEvaluator → K 线 + 纯函数）。
 *
 * 面板 id 已写入 contract.js 的 PRESETS / PANEL_TITLES，发布后不可改名
 * （布局、深链、localStorage 都按 id 定位）。
 */
import { registerPanel } from "../kernel/registry.js";
import { createStrategyPanel, remoteEvaluator } from "../strategies/adapter.js";
import { createVolTargetEvaluator, EXAMPLE_META } from "../strategies/example-vol-target.js";
import { api } from "../../core/http.js";

const SERVER_PANELS = Object.freeze([
  { panelId: "strategy.trend_decision", strategyId: "trend_decision", size: { w: 4, h: 3 } },
  { panelId: "strategy.turtle", strategyId: "turtle_breakout", size: { w: 4, h: 3 } },
  { panelId: "strategy.ema", strategyId: "ema_trend", size: { w: 4, h: 4 } },
  { panelId: "strategy.portfolio_backtest", strategyId: "portfolio_backtest", size: { w: 6, h: 4 } },
]);

for (const item of SERVER_PANELS) {
  registerPanel(createStrategyPanel({
    id: item.panelId,
    strategyId: item.strategyId,
    evaluate: remoteEvaluator(item.strategyId),
    size: item.size,
    // 元数据在 mount 时才拉取，这里先把真实依赖的端点声明在注册期，供离线/数据依赖提示使用。
    dataDeps: [
      "/strategies",
      `/strategies/${item.strategyId}/evaluate`,
    ],
  }));
}

registerPanel(createStrategyPanel({
  id: "strategy.example",
  strategyId: EXAMPLE_META.id,
  meta: EXAMPLE_META,
  evaluate: createVolTargetEvaluator(api),
  size: { w: 6, h: 4 },
}));
