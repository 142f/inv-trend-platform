/**
 * 策略面板契约 + 5 个注册面板 + 示例策略数学 + 四态/参数/标的联动/卸载 的测试。
 * 运行：cd frontend && node --test tests/cockpit-strategies.test.mjs
 */
import assert from "node:assert/strict";
import test from "node:test";
import { installDom } from "./dom-shim.mjs";

installDom();

const {
  validateStrategyMeta,
  validateStrategyResult,
  createStrategyPanel,
  remoteEvaluator,
} = await import("../app/cockpit/strategies/adapter.js");
const { renderStrategyResult } = await import("../app/cockpit/strategies/render.js");
const {
  evaluateVolTarget,
  createVolTargetEvaluator,
  EXAMPLE_META,
} = await import("../app/cockpit/strategies/example-vol-target.js");
const { getPanel } = await import("../app/cockpit/kernel/registry.js");
await import("../app/cockpit/panels/strategies.js");
const { h } = await import("../app/core/dom.js");

const tick = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));

const DEMO_META = {
  id: "demo_strategy",
  name: "演示策略",
  version: "1.2.0",
  timeframe: "D1",
  params: [
    { key: "targetVol", label: "目标波动", type: "number", default: 0.15 },
    {
      key: "mode",
      label: "模式",
      type: "select",
      default: "long",
      options: [
        { value: "long", label: "做多" },
        { value: "short", label: "做空" },
      ],
    },
    { key: "note", label: "备注", type: "text", default: "初始" },
  ],
  data_deps: ["/strategies/demo/evaluate"],
  requires_symbol: true,
};

const OK_RESULT = {
  strategy: { id: "demo_strategy", name: "演示策略", version: "1.2.0" },
  target: { market: "US", symbol: "AAPL" },
  status: "ok",
  reason: null,
  as_of: "2026-12-26",
  direction: 1,
  headline: "动量向上，目标权重 47.25%",
  metrics: [
    { label: "动量", value: "+232.01%", tone: "up" },
    { label: "权重", value: "47.25%", tone: "up" },
  ],
  position_hint: { weight: 0.4725, stop: 302.32, qty: null, basis: "示例依据" },
  evidence: ["口径一", "口径二"],
  series: [{ label: "净值", points: [{ x: "d1", y: 1 }, { x: "d2", y: 1.1 }] }],
  gaps: [],
  compute: { engine: "frontend/test", elapsed_ms: 12 },
};

function makeApi({ strategiesRows = [DEMO_META], evaluateImpl = null, klineBars = null } = {}) {
  const calls = { strategies: 0, evaluate: [], kline: [] };
  const api = {
    strategies: async () => {
      calls.strategies += 1;
      return { rows: strategiesRows };
    },
    strategyEvaluate: async (id, query, options) => {
      calls.evaluate.push({ id, query, options });
      if (evaluateImpl) return evaluateImpl(id, query);
      return OK_RESULT;
    },
    kline: async (market, symbol, query) => {
      calls.kline.push({ market, symbol, query });
      return { bars: klineBars ?? [] };
    },
  };
  return { api, calls };
}

function makeCtx({ symbol = { market: "US", symbol: "AAPL", name: "Apple" }, api, watchlist = [], onSymbolChange = null, refresh = null } = {}) {
  const cleanups = [];
  return {
    api,
    symbol,
    setSymbol: () => {},
    navigate: () => {},
    announce: () => {},
    getState: () => ({ watchlist, symbol }),
    registerCleanup: (fn) => cleanups.push(fn),
    refresh: refresh ?? (() => {}),
    onSymbolChange: onSymbolChange ? (fn) => {
      onSymbolChange(fn);
      return () => {};
    } : undefined,
    _cleanups: cleanups,
  };
}

function mountSpec(spec, ctx) {
  const container = h("div");
  const cleanup = spec.mount(container, ctx);
  return { container, cleanup };
}

async function mountWithResult(overrides = {}) {
  const { api, calls } = makeApi(overrides.api ?? {});
  const ctx = makeCtx({ api, ...(overrides.ctx ?? {}) });
  const spec = overrides.spec ?? createStrategyPanel({
    id: "strategy.test_demo",
    strategyId: DEMO_META.id,
    meta: overrides.staticMeta === null ? undefined : (overrides.staticMeta ?? DEMO_META),
    evaluate: overrides.evaluate ?? (async () => OK_RESULT),
  });
  const mounted = mountSpec(spec, ctx);
  await tick();
  return { ...mounted, ctx, calls, api, spec };
}

// ---------------------------------------------------------------------------
// 1. 契约校验
// ---------------------------------------------------------------------------

test("validateStrategyMeta：合法元数据通过；缺字段/坏类型逐项报问题", () => {
  assert.deepEqual(validateStrategyMeta(DEMO_META), []);

  for (const missing of ["id", "name", "version", "timeframe", "params", "data_deps", "requires_symbol"]) {
    const bad = { ...DEMO_META };
    delete bad[missing];
    const problems = validateStrategyMeta(bad);
    assert.ok(problems.some((p) => p.includes(missing)), `缺少 ${missing} 应被报告，实际：${problems.join("；")}`);
  }

  const badParam = {
    ...DEMO_META,
    params: [{ key: "x", label: "X", type: "date", default: 1 }],
  };
  assert.ok(validateStrategyMeta(badParam).some((p) => p.includes("type")));

  const noDefault = { ...DEMO_META, params: [{ key: "x", label: "X", type: "number" }] };
  assert.ok(validateStrategyMeta(noDefault).some((p) => p.includes("default")));

  assert.ok(validateStrategyMeta(null).length > 0);
  // camelCase 别名也应被接受。
  const camel = { ...DEMO_META, dataDeps: ["/x"], requiresSymbol: true };
  delete camel.data_deps;
  delete camel.requires_symbol;
  assert.deepEqual(validateStrategyMeta(camel), []);
});

test("validateStrategyResult：status/headline/metrics/direction/reason 与空壳指标", () => {
  assert.deepEqual(validateStrategyResult(OK_RESULT), []);

  assert.ok(validateStrategyResult({ status: "weird" }).some((p) => p.includes("status")));

  const noHeadline = { ...OK_RESULT, headline: "   " };
  assert.ok(validateStrategyResult(noHeadline).some((p) => p.includes("headline")));

  const metricsNotArray = { ...OK_RESULT, metrics: {} };
  assert.ok(validateStrategyResult(metricsNotArray).some((p) => p.includes("metrics")));

  const emptyMetrics = { ...OK_RESULT, metrics: [] };
  assert.ok(validateStrategyResult(emptyMetrics).some((p) => p.includes("空壳")));

  const allBlank = {
    ...OK_RESULT,
    metrics: [
      { label: "a", value: null },
      { label: "b", value: "—" },
      { label: "c", value: "" },
    ],
  };
  assert.ok(validateStrategyResult(allBlank).some((p) => p.includes("空")));

  const badDirection = { ...OK_RESULT, direction: 2 };
  assert.ok(validateStrategyResult(badDirection).some((p) => p.includes("direction")));

  for (const status of ["unavailable", "error", "insufficient_data"]) {
    assert.ok(
      validateStrategyResult({ status, reason: "" }).some((p) => p.includes("reason")),
      `${status} 无 reason 应报错`,
    );
    assert.deepEqual(
      validateStrategyResult({ status, reason: "后端命令失败：python x.py --flag" }),
      [],
      `${status} 带 reason 应通过`,
    );
  }
});

// ---------------------------------------------------------------------------
// 2. 注册完整性
// ---------------------------------------------------------------------------

test("注册完整性：5 个策略面板 id/kind/strategyId 正确，且均为策略分组", () => {
  const expected = {
    "strategy.trend_decision": "trend_decision",
    "strategy.turtle": "turtle_breakout",
    "strategy.ema": "ema_trend",
    "strategy.portfolio_backtest": "portfolio_backtest",
    "strategy.example": "example_vol_target",
  };
  for (const [panelId, strategyId] of Object.entries(expected)) {
    const spec = getPanel(panelId);
    assert.ok(spec, `面板未注册：${panelId}`);
    assert.equal(spec.kind, "strategy", `${panelId} kind`);
    assert.equal(spec.strategyId, strategyId, `${panelId} strategyId`);
    assert.equal(spec.group, "策略", `${panelId} group`);
    assert.equal(typeof spec.mount, "function");
  }
  const example = getPanel("strategy.example");
  assert.equal(example.requiresSymbol, true);
  assert.ok(example.dataDeps.some((d) => d.includes("/kline")), "示例面板应声明 kline 依赖");
  for (const id of ["strategy.trend_decision", "strategy.turtle", "strategy.ema", "strategy.portfolio_backtest"]) {
    assert.equal(getPanel(id).requiresSymbol, true);
    assert.ok(getPanel(id).dataDeps.some((d) => d.includes("/evaluate")));
  }
});

// ---------------------------------------------------------------------------
// 3. 参数区按 schema 生成，改值后原样进入 evaluate
// ---------------------------------------------------------------------------

test("参数区：number/select/text 控件按 schema 生成，变更后 evaluate 收到新参数", async () => {
  const seen = [];
  const { container, calls } = await mountWithResult({
    evaluate: async (_ctx, params) => {
      seen.push({ ...params });
      return OK_RESULT;
    },
  });

  const findInput = (label) => container.find(
    (node) => node.tagName === "INPUT" && node.getAttribute("aria-label") === label,
  );
  const findSelect = (label) => container.find(
    (node) => node.tagName === "SELECT" && node.getAttribute("aria-label") === label,
  );

  const numberInput = findInput("目标波动");
  assert.ok(numberInput, "number 控件存在");
  assert.equal(numberInput.getAttribute("type"), "number");
  assert.equal(numberInput.value, "0.15");

  const select = findSelect("模式");
  assert.ok(select, "select 控件存在");
  const options = select.children.filter((node) => node.tagName === "OPTION");
  assert.equal(options.length, 2, "两个选项");
  const selectedLong = options.find((o) => o.getAttribute("value") === "long");
  assert.ok(selectedLong && selectedLong.getAttribute("selected") !== null, "默认选中 long");

  const textInput = findInput("备注");
  assert.ok(textInput, "text 控件存在");
  assert.equal(textInput.value, "初始");

  // 初始求值收到默认参数。
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0], { targetVol: 0.15, mode: "long", note: "初始" });

  numberInput.dispatch("change", { target: { value: "0.3" } });
  await tick();
  assert.equal(seen.at(-1).targetVol, 0.3, "number 变更应转为数值并触发求值");

  select.dispatch("change", { target: { value: "short" } });
  await tick();
  assert.equal(seen.at(-1).mode, "short");

  textInput.dispatch("change", { target: { value: "改了" } });
  await tick();
  assert.equal(seen.at(-1).note, "改了");
  assert.equal(calls.evaluate.length, 0, "本地 evaluate 不经过 api.strategyEvaluate");
});

// ---------------------------------------------------------------------------
// 4. 四态渲染
// ---------------------------------------------------------------------------

test("ok 态：渲染 headline、指标、仓位与证据", async () => {
  const { container } = await mountWithResult();
  const text = container.textContent;
  assert.ok(text.includes("动量向上"), "headline 出现");
  assert.ok(text.includes("+232.01%"), "指标值出现");
  assert.ok(text.includes("目标权重"), "仓位字段出现");
  assert.ok(text.includes("未给出"), "qty=null 注明未给出");
  assert.ok(text.includes("口径一"), "证据出现");
  assert.ok(container.find((n) => String(n.className).includes("cp-strategy-conclusion--up")));
});

test("insufficient_data：只显示原因，不出现任何指标数字", async () => {
  const reason = "K 线不足：需要至少 81 根已完成日 K，当前仅 50 根";
  const { container } = await mountWithResult({
    evaluate: async () => ({
      status: "insufficient_data",
      reason,
      metrics: [],
      headline: null,
    }),
  });
  const text = container.textContent;
  assert.ok(text.includes("数据不足"));
  assert.ok(text.includes(reason));
  assert.equal(container.findAll((n) => String(n.className).includes("cp-metric")).length, 0);
  assert.ok(!text.includes("47.25%"), "非 ok 不得渲染 ok 指标");
});

test("unavailable：展示后端原因原文（含命令），不伪造数字", async () => {
  const reason = "该策略为前端示例适配器，后端 evaluate 返回 unavailable；命令：python strategies.py example";
  const { container } = await mountWithResult({
    evaluate: async () => ({ status: "unavailable", reason }),
  });
  const text = container.textContent;
  assert.ok(text.includes("当前不可用"));
  assert.ok(text.includes("python strategies.py example"));
  assert.equal(container.findAll((n) => String(n.className).includes("cp-metric")).length, 0);
  assert.ok(!text.includes("+232.01%"));
});

test("error：错误信息 + 重试入口，点击走 ctx.refresh", async () => {
  let refreshCount = 0;
  const { container, ctx } = await mountWithResult({
    evaluate: async () => {
      throw new Error("HTTP 500：策略引擎崩溃");
    },
    ctx: { refresh: () => { refreshCount += 1; } },
  });
  assert.ok(container.textContent.includes("策略引擎崩溃"));
  const retry = container.findAll((n) => n.tagName === "BUTTON").find((b) => b.textContent === "重试");
  assert.ok(retry, "存在重试按钮");
  retry.dispatch("click");
  assert.equal(refreshCount, 1, "重试调用 ctx.refresh");
  assert.equal(ctx.refresh, ctx.refresh);
});

// ---------------------------------------------------------------------------
// 5. 契约不符
// ---------------------------------------------------------------------------

test("契约不符：ok 但指标全空时渲染契约问题，不抛异常", async () => {
  const { container } = await mountWithResult({
    evaluate: async () => ({
      status: "ok",
      headline: "有结论",
      metrics: [{ label: "权重", value: "—" }],
      direction: 1,
    }),
  });
  assert.ok(container.textContent.includes("契约不符"));
  assert.ok(container.textContent.includes("空"));
  assert.ok(container.find((n) => String(n.className).includes("cp-strategy-contract")));
});

test("证据超过 8 条折叠为「还有 n 条」", () => {
  const result = {
    ...OK_RESULT,
    evidence: Array.from({ length: 12 }, (_, i) => `证据 ${i + 1}`),
  };
  const node = renderStrategyResult(result);
  // 折叠内容仍在 DOM（details 内），因此按结构断言：首个可见 ul 只有 8 条，其余进 details。
  const evidenceUls = node.findAll(
    (n) => n.tagName === "UL" && String(n.className).includes("cp-strategy-evidence"),
  );
  assert.equal(evidenceUls[0].children.filter((c) => c.tagName === "LI").length, 8);
  const details = node.find((n) => n.tagName === "DETAILS");
  assert.ok(details, "存在折叠容器");
  assert.ok(details.textContent.includes("还有 4 条"));
  assert.equal(
    details.findAll((n) => n.tagName === "LI").length,
    4,
    "折叠区含剩余 4 条",
  );
});

// ---------------------------------------------------------------------------
// 6. 示例策略数学
// ---------------------------------------------------------------------------

/** 构造 81 根：前 60 个对数收益 +u，后 20 个在 ±v 间交替（净变动 0），全程单调上涨。 */
function controlledBars(u = 0.02, v = 0.02, n = 81) {
  const closes = [100];
  for (let i = 1; i < n; i += 1) {
    let r;
    if (i <= 60) r = u;
    else r = (i - 61) % 2 === 0 ? v : -v;
    closes.push(closes[i - 1] * Math.exp(r));
  }
  return closes.map((close, i) => ({ close, date: `d${String(i).padStart(2, "0")}` }));
}

test("evaluateVolTarget：上涨 → direction=1，权重=min(上限,0.15/σann)，止损<收盘", () => {
  const bars = controlledBars();
  const result = evaluateVolTarget(bars);
  assert.equal(result.status, "ok");
  assert.equal(result.direction, 1);

  const sigmaDaily = 0.02; // 后 20 个对数收益 ±0.02、均值 0，总体标准差恰为 0.02
  const sigmaAnn = sigmaDaily * Math.sqrt(252);
  assert.ok(Math.abs(sigmaAnn - 0.31749) < 1e-4, `σ_ann 手算 0.31749，实际 ${sigmaAnn}`);

  const expectedWeight = Math.min(0.6, 0.15 / sigmaAnn);
  assert.ok(Math.abs(expectedWeight - 0.472456) < 1e-4);
  assert.ok(Math.abs(result.position_hint.weight - expectedWeight) < 1e-9);
  assert.equal(result.metrics.find((m) => m.label === "目标权重").value, "47.25%");

  const last = bars.at(-1).close;
  const stopDistance = Math.max(0.03, 2 * sigmaDaily * Math.sqrt(5));
  assert.ok(Math.abs(stopDistance - 0.089443) < 1e-5);
  assert.ok(result.position_hint.stop < last);
  assert.ok(Math.abs(result.position_hint.stop / last - (1 - stopDistance)) < 1e-9);
  // 5 日 2σ 公式与口径写入证据
  assert.ok(result.evidence.some((e) => e.includes("√5") && e.includes("2σ")));
  assert.equal(result.compute.engine, "frontend/example-vol-target");
});

test("evaluateVolTarget：下跌 → direction=-1；横盘 → direction=0、权重 0、止损走 3% 下限", () => {
  const down = evaluateVolTarget(controlledBars(-0.02, 0.02));
  assert.equal(down.direction, -1);
  assert.ok(down.metrics.find((m) => m.label === "60 日动量").value.startsWith("-"));

  const flat = evaluateVolTarget(Array.from({ length: 81 }, () => ({ close: 100 })));
  assert.equal(flat.status, "ok");
  assert.equal(flat.direction, 0);
  assert.equal(flat.position_hint.weight, 0);
  assert.equal(flat.position_hint.stop, 97); // 100 × (1-3%)
});

test("evaluateVolTarget：不足 81 根 → insufficient_data 且原因含所需根数", () => {
  const result = evaluateVolTarget(Array.from({ length: 50 }, (_, i) => ({ close: 100 + i })));
  assert.equal(result.status, "insufficient_data");
  assert.ok(result.reason.includes("81"));
  assert.equal(result.direction, null);
  assert.deepEqual(result.metrics, []);
});

test("createVolTargetEvaluator：经 ctx.api.kline 取数并透传标的与参数", async () => {
  const bars = controlledBars();
  const { api, calls } = makeApi({ klineBars: bars });
  const evaluator = createVolTargetEvaluator(api);
  const ctx = makeCtx({ api });
  const result = await evaluator(ctx, { targetVol: 0.15, lookback: 60 });
  assert.equal(calls.kline.length, 1);
  assert.deepEqual(calls.kline[0].market, "US");
  assert.equal(calls.kline[0].symbol, "AAPL");
  assert.equal(result.status, "ok");
  assert.equal(result.target.symbol, "AAPL");
});

// ---------------------------------------------------------------------------
// 7. 无标的不请求
// ---------------------------------------------------------------------------

test("无当前标的：显示引导空态，且不请求注册表/求值", async () => {
  const { api, calls } = makeApi();
  const ctx = makeCtx({ api, symbol: {} });
  const spec = createStrategyPanel({
    id: "strategy.test_no_symbol",
    strategyId: "demo_strategy",
    evaluate: async () => OK_RESULT,
  });
  const container = h("div");
  spec.mount(container, ctx);
  await tick();

  assert.ok(container.textContent.includes("需要先选一只标的"));
  assert.ok(container.textContent.includes("在行情表/自选里点一行"));
  assert.equal(calls.strategies, 0, "无标的不得请求注册表");
  assert.equal(calls.evaluate.length, 0, "无标的不得求值");
});

// ---------------------------------------------------------------------------
// 8. 卸载后 symbol 变化不触发新请求；卸载前变化会重算
// ---------------------------------------------------------------------------

test("标的联动：挂载中变化重新求值；dispose 后变化不再发请求且中断信号已触发", async () => {
  let symbolHandler = null;
  const evalCalls = [];
  const signals = [];
  const { api } = makeApi();
  const ctx = makeCtx({
    api,
    symbol: { market: "US", symbol: "AAPL" },
    onSymbolChange: (fn) => { symbolHandler = fn; },
  });
  const spec = createStrategyPanel({
    id: "strategy.test_symbol",
    strategyId: "demo_strategy",
    meta: DEMO_META,
    evaluate: async (evalCtx) => {
      evalCalls.push(evalCtx.symbol.symbol);
      signals.push(evalCtx.signal);
      return OK_RESULT;
    },
  });
  const container = h("div");
  const cleanup = spec.mount(container, ctx);
  await tick();
  assert.deepEqual(evalCalls, ["AAPL"]);

  // 挂载中切换标的：同一面板内重新求值（不新增面板）。
  ctx.symbol = { market: "US", symbol: "MSFT" };
  symbolHandler();
  await tick();
  assert.deepEqual(evalCalls, ["AAPL", "MSFT"]);

  // 卸载（内核同时会调 ctx.dispose 与 mount 返回的 cleanup）。
  cleanup();
  ctx._cleanups.forEach((fn) => fn());
  assert.equal(signals.at(-1).aborted, true, "卸载应中止进行中的请求信号");

  ctx.symbol = { market: "US", symbol: "NVDA" };
  symbolHandler();
  await tick();
  assert.deepEqual(evalCalls, ["AAPL", "MSFT"], "卸载后 symbol 变化不得触发新求值");
});

// ---------------------------------------------------------------------------
// 附加：远程求值器的 symbols 聚合 + 注册表找不到元数据
// ---------------------------------------------------------------------------

test("remoteEvaluator：portfolio_backtest 聚合当前标的 + 自选前 5", async () => {
  const { api, calls } = makeApi();
  const evaluator = remoteEvaluator("portfolio_backtest");
  const ctx = makeCtx({
    api,
    symbol: { market: "US", symbol: "AAPL" },
    watchlist: [
      { market: "US", symbol: "MSFT" },
      { market: "A", symbol: "600519" },
      { market: "US", symbol: "NVDA" },
      { market: "US", symbol: "TSLA" },
      { market: "HK", symbol: "00700" },
      { market: "US", symbol: "AMZN" }, // 第 6 个，应被截断
    ],
  });
  await evaluator(ctx, { targetVol: 0.15 });
  assert.equal(calls.evaluate.length, 1);
  const query = calls.evaluate[0].query;
  assert.equal(query.market, "US");
  assert.equal(query.symbol, "AAPL");
  assert.equal(
    query.symbols,
    "US:AAPL,US:MSFT,A:600519,US:NVDA,US:TSLA,HK:00700",
  );
  assert.ok(!query.symbols.includes("AMZN"), "自选只取前 5");
  assert.equal(query.targetVol, 0.15);
});

test("懒加载元数据找不到：panelError 明确提示注册表里没有该策略", async () => {
  const { container } = await mountWithResult({
    api: { strategiesRows: [] },
    staticMeta: null,
  });
  assert.ok(container.textContent.includes("注册表里没有该策略"));
});

test("示例元数据可通过 validateStrategyMeta 且参数默认值与纯函数一致", () => {
  assert.deepEqual(validateStrategyMeta(EXAMPLE_META), []);
  const defaults = Object.fromEntries(EXAMPLE_META.params.map((p) => [p.key, p.default]));
  assert.deepEqual(defaults, {
    targetVol: 0.15,
    maxWeight: 0.6,
    lookback: 60,
    stopSigma: 2,
  });
});

test("参数类型归一：后端 int/float/str/enum 也合法，控件按 number/select 渲染", async () => {
  const { normalizeParamType } = await import("../app/cockpit/strategies/adapter.js");
  assert.equal(normalizeParamType("int"), "number");
  assert.equal(normalizeParamType("float"), "number");
  assert.equal(normalizeParamType("str"), "text");
  assert.equal(normalizeParamType("enum"), "select");
  assert.equal(normalizeParamType("number"), "number");
  assert.equal(normalizeParamType("weird"), "weird", "未知写法原样返回，交给校验报错");

  const backendMeta = {
    id: "turtle_breakout",
    name: "海龟突破",
    version: "1.0.0",
    timeframe: "D1",
    requires_symbol: true,
    data_deps: ["kline", "quote"],
    params: [
      { key: "lookback", label: "通道周期（日）", type: "int", default: 55, min: 20, max: 100 },
      { key: "target_vol", label: "目标年化波动率", type: "float", default: 0.15, min: 0.01, max: 0.5 },
    ],
  };
  assert.deepEqual(validateStrategyMeta(backendMeta), [], "后端注册表的 int/float 不应被当成非法类型");

  const { container } = await mountWithResult({
    spec: createStrategyPanel({
      id: "strategy.test_turtle",
      strategyId: "turtle_breakout",
      meta: backendMeta,
      evaluate: async () => ({ status: "ok", headline: "ok", metrics: [], evidence: [] }),
    }),
  });
  // 递归找控件：极简 DOM 的 querySelector 只认 #id 与 tbody tr[data-key]
  const walk = (node, hit = []) => {
    for (const child of node?.children ?? []) {
      if (child.getAttribute?.("data-key")) hit.push(child);
      walk(child, hit);
    }
    return hit;
  };
  const controls = walk(container);
  assert.deepEqual(controls.map((node) => node.getAttribute("data-key")), ["lookback", "target_vol"]);
  for (const node of controls) {
    assert.equal(node.getAttribute("type"), "number", `${node.getAttribute("data-key")} 应渲染成数字输入框`);
  }
  assert.equal(controls[0].getAttribute("min"), "20", "min/max 透传给原生控件");
  assert.equal(controls[0].getAttribute("max"), "100");
});

test("注册表只拉一次：同页多个策略面板共用一次 /api/strategies", async () => {
  // 回归：5 个服务端面板各自 mount 时都请求一次注册表（实测默认布局出现两次 /api/strategies）。
  const { api, calls } = makeApi({ strategiesRows: [DEMO_META] });
  const ctx = makeCtx({ api });
  const a = createStrategyPanel({
    id: "strategy.cache_a", strategyId: DEMO_META.id, evaluate: async () => OK_RESULT,
  });
  const b = createStrategyPanel({
    id: "strategy.cache_b", strategyId: DEMO_META.id, evaluate: async () => OK_RESULT,
  });
  const ca = h("div"); const cb = h("div");
  a.mount(ca, ctx); b.mount(cb, ctx);
  await tick(20);
  assert.equal(calls.strategies, 1, "第二个面板应命中缓存");
  assert.match(ca.textContent, /演示策略/);
  assert.match(cb.textContent, /演示策略/);
});
