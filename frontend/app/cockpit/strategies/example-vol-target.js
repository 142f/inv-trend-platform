/**
 * 前端示例策略：波动率目标（vol-target）。
 *
 * 这是一条**纯前端教学口径**的客户端策略：只吃 K 线收盘价，不依赖后端计算，
 * 用于演示「客户端策略」扩展路径与契约形状。它不是后端验收策略，
 * 也没有计交易成本、滑点、涨跌停与停牌约束，结论不构成投资建议。
 *
 * 口径（与文档一致）：
 * - 仅使用已完成 K 线（显式标记 completed/is_completed/closed=false 的最后一根剔除）；
 * - 动量 momentum = close / close[-lookback] - 1；
 * - 日波动 σ_daily = 最近 20 个日对数收益的总体标准差（除以 n）；
 * - 年化波动 σ_ann = σ_daily × √252；
 * - 方向 direction：momentum>0 → 1，<0 → -1，否则 0；
 * - 目标权重 weight：direction=0 时为 0；否则 min(maxWeight, targetVol / σ_ann)；
 *   σ_ann 为 0（如全程等涨跌幅）时取 maxWeight（风险预算公式无有限解，按权重上限处理）；
 * - 止损 stop = close × (1 - max(0.03, stopSigma × σ_daily × √5))，
 *   即「5 日 2σ」：用日波动外推 5 个交易日，并保留至少 3% 的硬止损距离。
 *
 * 同一份 evaluateVolTarget 不依赖 DOM / fetch，可直接在 node 测试中调用。
 */

export const EXAMPLE_STRATEGY_ID = "example_vol_target";

export const EXAMPLE_META = Object.freeze({
  id: EXAMPLE_STRATEGY_ID,
  name: "波动率目标示例",
  version: "1.0.0",
  timeframe: "D1",
  category: "示例 / 风险预算",
  description: "前端教学示例：按 60 日动量定方向、按年化波动做风险预算权重，并给出 5 日 2σ 止损。",
  engine: "frontend/example-vol-target",
  params: [
    { key: "targetVol", label: "目标年化波动", type: "number", default: 0.15, min: 0.01, max: 1, step: 0.01 },
    { key: "maxWeight", label: "最大权重", type: "number", default: 0.6, min: 0, max: 1, step: 0.05 },
    { key: "lookback", label: "动量回看（日）", type: "number", default: 60, min: 5, max: 250, step: 1 },
    { key: "stopSigma", label: "止损 σ 倍数", type: "number", default: 2, min: 0.5, max: 5, step: 0.5 },
  ],
  data_deps: ["/kline/{market}/{symbol}"],
  requires_symbol: true,
});

const SQRT_252 = Math.sqrt(252);
const SQRT_5 = Math.sqrt(5);
const MIN_STOP_DISTANCE = 0.03;
const VOL_WINDOW = 20;

function toFiniteNumber(value) {
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

/** 剔除未完成 bar 与收盘价非法的 bar。 */
function completedCloses(bars) {
  if (!Array.isArray(bars)) return [];
  const closes = [];
  for (const bar of bars) {
    if (!bar || typeof bar !== "object") continue;
    if (bar.completed === false || bar.is_completed === false || bar.closed === false) continue;
    const close = toFiniteNumber(bar.close);
    if (close === null || close <= 0) continue;
    closes.push({ close, date: bar.date ?? bar.trade_date ?? bar.as_of ?? null });
  }
  return closes;
}

function signedPercent(fraction, digits = 2) {
  const sign = fraction > 0 ? "+" : "";
  return `${sign}${(fraction * 100).toFixed(digits)}%`;
}

function plainPercent(fraction, digits = 2) {
  return `${(fraction * 100).toFixed(digits)}%`;
}

/**
 * 纯函数：根据 K 线求值。
 *
 * @param {Array<{close:number,date?:string}>} bars 已完成 K 线（也接受纯数字收盘价数组）
 * @param {{targetVol?:number,maxWeight?:number,lookback?:number,stopSigma?:number}} [params]
 * @param {{market?:string,symbol?:string,name?:string}|null} [target]
 * @returns {object} 符合 StrategyResult 形状的结果
 */
export function evaluateVolTarget(bars, params = {}, target = null) {
  const targetVol = toFiniteNumber(params.targetVol) ?? 0.15;
  const maxWeight = toFiniteNumber(params.maxWeight) ?? 0.6;
  const lookback = Math.max(1, Math.floor(toFiniteNumber(params.lookback) ?? 60));
  const stopSigma = toFiniteNumber(params.stopSigma) ?? 2;

  // 同时支持 number[] 与 {close}[]。
  const normalized = Array.isArray(bars)
    ? bars.map((bar) => (typeof bar === "number" ? { close: bar } : bar))
    : [];
  const completed = completedCloses(normalized);
  const need = lookback + VOL_WINDOW + 1; // lookback 动量 + 20 日波动窗口（20 个收益需 21 根收盘）
  const asOf = completed.length ? completed[completed.length - 1].date : null;

  const baseResult = {
    strategy: { ...EXAMPLE_META },
    target: target ?? null,
    as_of: asOf,
    gaps: [],
    compute: { engine: "frontend/example-vol-target" },
  };

  if (completed.length < need) {
    return {
      ...baseResult,
      status: "insufficient_data",
      reason: `K 线不足：计算 ${lookback} 日动量与 ${VOL_WINDOW} 日波动至少需要 ${need} 根已完成日 K，当前仅 ${completed.length} 根。`,
      direction: null,
      headline: null,
      metrics: [],
      position_hint: null,
      evidence: [
        `需要 ${need} 根，实际可用 ${completed.length} 根；缺失的 K 线不补零、不推测。`,
      ],
    };
  }

  const closes = completed.map((item) => item.close);
  const n = closes.length;
  const last = closes[n - 1];
  const lookbackBase = closes[n - 1 - lookback];
  const momentum = last / lookbackBase - 1;

  // 最近 20 个日对数收益。
  const returns = [];
  for (let i = n - VOL_WINDOW; i < n; i += 1) {
    returns.push(Math.log(closes[i] / closes[i - 1]));
  }
  const mean = returns.reduce((sum, value) => sum + value, 0) / returns.length;
  const variance = returns.reduce((sum, value) => sum + (value - mean) ** 2, 0) / returns.length;
  const sigmaDaily = Math.sqrt(variance);
  const sigmaAnn = sigmaDaily * SQRT_252;

  const direction = momentum > 0 ? 1 : momentum < 0 ? -1 : 0;

  let weight = 0;
  if (direction !== 0) {
    if (sigmaAnn > 0 && Number.isFinite(sigmaAnn)) {
      weight = Math.min(maxWeight, targetVol / sigmaAnn);
    } else {
      // 零波动时 targetVol/σ 无有限解，按权重上限处理，并在证据中说明。
      weight = maxWeight;
    }
  }

  const stopDistance = Math.max(MIN_STOP_DISTANCE, stopSigma * sigmaDaily * SQRT_5);
  const stop = last * (1 - stopDistance);

  const directionWord = direction === 1 ? "动量向上" : direction === -1 ? "动量向下" : "动量中性";
  const headline = `${directionWord}（${signedPercent(momentum)}），风险预算权重 ${plainPercent(weight, 1)}，参考止损 ${stop.toFixed(2)}`;

  const evidence = [
    `仅使用已完成 K 线 ${n} 根（最新日期 ${asOf ?? "未知"}）；未完成的最后一根不参与计算。`,
    `动量口径：close / ${lookback} 日前收盘 - 1 = ${momentum.toFixed(4)}（${signedPercent(momentum)}）。`,
    `波动口径：最近 ${VOL_WINDOW} 个日对数收益的总体标准差 σ_daily=${sigmaDaily.toFixed(6)}，年化 σ_ann=σ_daily×√252=${sigmaAnn.toFixed(4)}。`,
    direction === 0
      ? `方向为 0（横盘），按口径目标权重为 0。`
      : `权重口径：direction=${direction}，weight=min(${maxWeight}, ${targetVol} / ${sigmaAnn.toFixed(4)})=${weight.toFixed(4)}（${plainPercent(weight, 2)}）。`,
    `止损口径（5 日 2σ）：close×(1-max(3%, ${stopSigma}×σ_daily×√5))；max 项=${Math.max(MIN_STOP_DISTANCE, stopSigma * sigmaDaily * SQRT_5).toFixed(4)}，止损价=${stop.toFixed(2)}。`,
    "本策略为前端教学示例，未计交易成本、滑点与涨跌停/停牌约束；负动量仅表示信号方向，示例不构成做空建议或投资建议，也不是后端验收策略。",
  ];

  return {
    ...baseResult,
    status: "ok",
    reason: null,
    direction,
    headline,
    metrics: [
      { label: `${lookback} 日动量`, value: signedPercent(momentum), tone: direction === 1 ? "up" : direction === -1 ? "down" : "flat" },
      { label: "年化波动率", value: plainPercent(sigmaAnn), tone: "flat" },
      { label: "目标权重", value: plainPercent(weight), tone: direction === 1 ? "up" : direction === -1 ? "down" : "flat" },
      { label: "止损距离（5 日）", value: plainPercent(stopDistance), tone: "down" },
      { label: "最新收盘", value: last.toFixed(2), tone: "flat" },
    ],
    position_hint: {
      weight,
      stop,
      qty: null,
      basis: `${lookback} 日动量定方向；权重=min(最大权重 ${maxWeight}, 目标波动 ${targetVol}/年化波动 ${sigmaAnn.toFixed(4)})；止损=收盘×(1-max(3%, ${stopSigma}×日波动×√5))，为 5 日 2σ 示例口径。`,
    },
    evidence,
    series: null,
  };
}

/**
 * 客户端求值器：先通过 ctx.api.kline 取 K 线，再交给纯函数。
 * 面板里禁止直接 fetch；这里复用 core/http 的 api 门面。
 *
 * @param {object} api 可选注入的 api（默认由 panels/strategies.js 传入单例）
 */
export function createVolTargetEvaluator(api) {
  return async function evaluate(ctx, params = {}) {
    const symbol = ctx?.symbol ?? {};
    const lookback = Number(params.lookback) || 60;
    // 多取一些，保证 lookback+21 根可用；后端按 limit 截断时由不足判定显式报错。
    const limit = Math.max(120, lookback + 40);
    const payload = await api.kline(symbol.market, symbol.symbol, { limit });
    const bars = payload?.bars ?? payload?.rows ?? [];
    return evaluateVolTarget(bars, params, {
      market: symbol.market,
      symbol: symbol.symbol,
      name: symbol.name ?? null,
    });
  };
}
