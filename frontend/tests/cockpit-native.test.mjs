/**
 * 原生数据面板（cockpit/native*）测试。
 *
 * 覆盖：
 * 1. 注册完整性（id / validatePanel / requiresSymbol / dataDeps / 标题）；
 * 2. 每个面板 ok / unavailable / error 三态（unavailable 不渲染指标行与表格）；
 * 3. 关键交互（行情行点击 setSymbol、K 线周期切换重新请求、空自选文案、行情缺失行）；
 * 4. 卸载清理（quote-table.destroy 计次；同容器重复 mount/unmount 3 次）；
 * 5. positions / portfolio / ops 不可用分支给可执行命令。
 *
 * 运行：node --test tests/cockpit-native.test.mjs
 */
import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";
import { installDom, createStorage } from "./dom-shim.mjs";
import { h } from "../app/core/dom.js";
import { PANEL_TITLES } from "../app/cockpit/contract.js";
import { getPanel, validatePanel } from "../app/cockpit/kernel/registry.js";
import "../app/cockpit/panels/native.js";

installDom();

const flush = (ms = 30) => new Promise((resolve) => setTimeout(resolve, ms));

const NATIVE_IDS = [
  "cockpit.summary",
  "market.indices",
  "market.breadth",
  "market.quotes",
  "market.watchlist",
  "market.search",
  "symbol.detail",
  "symbol.kline",
  "symbol.indicators",
  "symbol.decision",
  "symbol.fundamentals",
  "positions.ledger",
  "portfolio.risk",
  "ops.health",
  "ops.events",
];

const SYMBOL_PANELS = new Set([
  "symbol.detail", "symbol.kline", "symbol.indicators", "symbol.decision", "symbol.fundamentals",
]);

/* ---------------- 夹具 ---------------- */

const QUOTE_ROW = {
  market: "US", symbol: "AAPL", name: "Apple Inc.", close: 212.5, change: 1.2,
  change_pct: 0.57, volume: 1000, turnover: null, as_of: "2026-12-24",
};
const INDEX_ROW = {
  market: "US", symbol: "GSPC", name: "标普500", close: 5800.12, change: 10.0,
  change_pct: 0.17, high: 5810, low: 5780, prev_close: 5790, turnover: null, as_of: "2026-12-24",
};
const BARS = Array.from({ length: 30 }, (_, i) => ({
  date: `2026-12-${String((i % 24) + 1).padStart(2, "0")}`,
  open: 200 + i * 0.2, high: 201 + i * 0.2, low: 199 + i * 0.2,
  close: 200.5 + i * 0.2, volume: 1000 + i,
}));

const FIXTURES = {
  summary: {
    status: "ok", as_of: "2026-12-24",
    market_state: { stance: "neutral", headline: "市场震荡，控制仓位", evidence: [] },
    positions: { status: "ok", positions: [{ market: "US", symbol: "AAPL", qty: 10, avg_price: 200, unrealized_pnl: 125 }] },
    watchlist: [], gaps: [],
  },
  bootstrap: {
    indices: [INDEX_ROW],
    quotes: { rows: [QUOTE_ROW] },
  },
  quotes: { total: 1, truncated: false, rows: [QUOTE_ROW] },
  search: { rows: [QUOTE_ROW] },
  detail: {
    quote: {
      market: "US", symbol: "AAPL", name: "Apple Inc.", close: 212.5, change: 1.2, change_pct: 0.57,
      open: 210, high: 213, low: 209, prev_close: 211.3, volume: 1000, turnover: null,
      currency: "USD", price_digits: 2, as_of: "2026-12-24", source: "yahoo",
    },
    stats: [{ label: "今开", value: "210.00" }, { label: "最高", value: "213.00" }],
    source: "yahoo", data_gaps: ["成交额字段源未提供"],
  },
  indicators: {
    bar_count: 30, last_bar: "2026-12-24", trend_score: 66.7, warmup_ok: true,
    groups: [{ title: "趋势结构", items: [
      { label: "站上 SMA20", value: "是", cls: "up" },
      { label: "站上 SMA60", value: "否", cls: "down" },
      { label: "收盘", value: "212.50" },
    ] }],
    missing: [],
  },
  kline: { adjust: "qfq", source: "yahoo", bars: BARS },
  decision: {
    status: "ok", stance: "bullish", stance_label: "趋势向上", headline: "可持有，回踩不破则继续观察",
    action: "持有", evidence: [{ label: "收盘价", value: "212.50" }],
    trigger: "回踩 SMA20 不破", invalidation: "收盘跌破 SMA50",
    data_time: { as_of: "2026-12-24", last_bar: "2026-12-24", bar_count: 30 },
  },
  fundamentals: {
    status: "ok",
    fields: [{ label: "每股收益(TTM)", value: "8.98", raw: 8.98 }],
    valuation: { status: "ok", pe_percentile: 60, median_pe: 24, sample: 164 },
    peers: { cheaper: [], richer: [] },
    data_time: { as_of: "2026-12-24" },
  },
  positions: {
    status: "ok", generated_at: "2026-12-24T08:00:00+08:00",
    positions: [{
      market: "US", symbol: "AAPL", qty: 10, avg_price: 200, last_price: 212.5,
      unrealized_pnl: 125, stop: 190, opened_at: "2026-12-20",
    }],
    summary: { count: 1, notional: 2125, unrealized_pnl: 125, realized_pnl: 0 },
    gaps: [],
  },
  portfolio: {
    status: "ok", equity: 100000, gross_leverage: 0.1,
    positions: [{ symbol: "AAPL", side: "long", weight: 0.1, notional: 10000, unrealized_pnl: 125, cluster: "科技" }],
    concentration: {
      by_cluster: [{ cluster: "科技", weight: 0.1, positions: 1, notional: 10000 }],
      by_symbol_top5: [{ symbol: "AAPL", weight: 0.1 }],
      hhi: 0.01,
    },
    drawdown: { current_pct: -0.02, peak: 100, trough: 98, limit_pct: -0.1, breached: false },
    warnings: [], gaps: [],
  },
  health: {
    status: "ok", healthy: true,
    last_run: "2026-12-28T01:00:00+08:00", last_ok: "2026-12-28T01:00:00+08:00",
    consecutive_failures: 0,
    tasks: { scan: { status: "ok", last_run: "2026-12-28T01:00:00+08:00" } },
  },
  events: {
    events: [{
      ts: "2026-12-28T01:00:00+08:00", level: "CRITICAL", type: "scheduler:failed",
      symbol: "AAPL", summary: "扫描任务连续失败",
    }],
  },
};

/** 每个面板的主取数方法与成功断言。 */
const OK_CASES = {
  "cockpit.summary": { method: "decisionSummary", payload: FIXTURES.summary, text: ["市场震荡", "今日结论"] },
  "market.indices": { method: "cockpitBootstrap", payload: FIXTURES.bootstrap, text: ["标普500", "源未提供"] },
  "market.breadth": { method: "cockpitBootstrap", payload: FIXTURES.bootstrap, text: ["观察池 1 只", "涨 1"] },
  "market.quotes": { method: "quotes", payload: FIXTURES.quotes, text: ["Apple Inc.", "AAPL"] },
  "market.watchlist": {
    method: "quotes", payload: FIXTURES.quotes, watchlist: [{ market: "US", symbol: "AAPL", name: "Apple Inc.", group: "默认分组" }],
    text: ["Apple Inc.", "默认分组"],
  },
  "market.search": { method: "search", payload: FIXTURES.search, text: ["Apple Inc."], search: true },
  "symbol.detail": {
    routes: { quote: FIXTURES.detail, indicators: FIXTURES.indicators },
    text: ["Apple Inc.", "212.50", "数据时间", "通过率 1/2"],
  },
  "symbol.kline": { method: "kline", payload: FIXTURES.kline, text: ["30 根", "图表不可用"] },
  "symbol.indicators": { method: "indicators", payload: FIXTURES.indicators, text: ["66.7 / 100", "趋势结构"] },
  "symbol.decision": { method: "decision", payload: FIXTURES.decision, text: ["可持有", "回踩 SMA20"] },
  "symbol.fundamentals": { method: "fundamentals", payload: FIXTURES.fundamentals, text: ["每股收益(TTM)", "8.98"] },
  "positions.ledger": { method: "positions", payload: FIXTURES.positions, text: ["AAPL", "占比", "浮盈亏"] },
  "portfolio.risk": { method: "portfolio", payload: FIXTURES.portfolio, text: ["HHI 集中度", "科技", "回撤"] },
  "ops.health": { method: "opsHealth", payload: FIXTURES.health, text: ["正常", "最后运行", "任务清单"] },
  "ops.events": { method: "opsEvents", payload: FIXTURES.events, text: ["CRITICAL", "扫描任务连续失败"] },
};

/** 不可用分支：reason 必须出现在 DOM；不允许渲染指标条/表格冒充值。 */
const UNAVAILABLE_CASES = {
  "cockpit.summary": { method: "decisionSummary", payload: { status: "unavailable", reason: "决策摘要服务未配置" }, reason: "决策摘要服务未配置" },
  "market.indices": {
    routes: { cockpitBootstrap: new Error("bootstrap down"), quotes: { indices: [] } },
    reason: "指数行情不可用",
  },
  "market.breadth": { method: "cockpitBootstrap", payload: { status: "unavailable", reason: "涨跌家数源未接入" }, reason: "涨跌家数源未接入" },
  "market.quotes": { method: "quotes", payload: { status: "unavailable", reason: "行情源暂不可用" }, reason: "行情源暂不可用" },
  "market.watchlist": {
    method: "quotes", payload: { status: "unavailable", reason: "自选行情源暂不可用" },
    watchlist: [{ market: "US", symbol: "AAPL", name: "Apple" }], reason: "自选行情源暂不可用",
  },
  "market.search": { method: "search", payload: { status: "unavailable", reason: "搜索服务暂不可用" }, reason: "搜索服务暂不可用", search: true },
  "symbol.detail": { routes: { quote: { status: "unavailable", reason: "标的不在当前快照中" } }, reason: "标的不在当前快照中" },
  "symbol.kline": { method: "kline", payload: { status: "unavailable", reason: "K 线数据源未覆盖该标的" }, reason: "K 线数据源未覆盖该标的" },
  "symbol.indicators": { method: "indicators", payload: { status: "unavailable", reason: "指标计算样本不足且源不可用" }, reason: "指标计算样本不足且源不可用" },
  "symbol.decision": { method: "decision", payload: { status: "unavailable", reason: "决策引擎未就绪" }, reason: "决策引擎未就绪" },
  "symbol.fundamentals": { method: "fundamentals", payload: { status: "unavailable", reason: "A/H 股基本面数据源未接入" }, reason: "A/H 股基本面数据源未接入" },
  "positions.ledger": { method: "positions", payload: { status: "unavailable", reason: "尚未生成持仓快照" }, reason: "尚未生成持仓快照" },
  "portfolio.risk": { method: "portfolio", payload: { status: "unavailable", reason: "组合风险缺少持仓快照" }, reason: "组合风险缺少持仓快照" },
  "ops.health": { method: "opsHealth", payload: { status: "unavailable", reason: "心跳文件不存在" }, reason: "心跳文件不存在" },
  "ops.events": { method: "opsEvents", payload: { status: "unavailable", reason: "事件存储尚未初始化" }, reason: "事件存储尚未初始化" },
};

const ERROR_CASES = {
  "cockpit.summary": { method: "decisionSummary", message: "摘要接口超时" },
  "market.indices": {
    routes: { cockpitBootstrap: new Error("指数接口 500"), quotes: new Error("指数接口 500") },
    message: "指数接口 500",
  },
  "market.breadth": { method: "cockpitBootstrap", message: "广度接口 500" },
  "market.quotes": { method: "quotes", message: "行情接口超时" },
  "market.watchlist": {
    method: "quotes", message: "自选行情超时",
    watchlist: [{ market: "US", symbol: "AAPL", name: "Apple Inc." }],
  },
  "market.search": { method: "search", message: "搜索服务异常", search: true },
  "symbol.detail": { method: "quote", message: "标的详情 404" },
  "symbol.kline": { method: "kline", message: "K 线接口失败" },
  "symbol.indicators": { method: "indicators", message: "指标接口失败" },
  "symbol.decision": { method: "decision", message: "决策接口失败" },
  "symbol.fundamentals": { method: "fundamentals", message: "基本面接口失败" },
  "positions.ledger": { method: "positions", message: "持仓接口失败" },
  "portfolio.risk": { method: "portfolio", message: "组合接口失败" },
  "ops.health": { method: "opsHealth", message: "健康接口失败" },
  "ops.events": { method: "opsEvents", message: "事件接口失败" },
};

/* ---------------- 测试工具 ---------------- */

function createApi(routes = {}) {
  const calls = [];
  const api = {};
  const methods = [
    "decisionSummary", "cockpitBootstrap", "quotes", "search", "quote", "indicators",
    "kline", "decision", "fundamentals", "positions", "portfolio", "opsHealth", "opsEvents",
  ];
  for (const method of methods) {
    api[method] = async (...args) => {
      calls.push({ method, args });
      const handler = routes[method];
      if (handler instanceof Error) throw handler;
      if (typeof handler === "function") return handler(...args);
      return handler;
    };
  }
  return { api, calls };
}

function mountPanel(id, {
  api, watchlist = [], symbol = { market: "US", symbol: "AAPL", name: "Apple Inc." },
  setSymbol, announce, navigate, getState,
} = {}) {
  const container = h("div");
  const cleanups = [];
  const ctx = {
    api,
    symbol,
    setSymbol: setSymbol ?? (() => {}),
    announce: announce ?? (() => {}),
    navigate: navigate ?? (() => {}),
    getState: getState ?? (() => ({ watchlist })),
    registerCleanup: (fn) => cleanups.push(fn),
    refresh: () => {},
  };
  const spec = getPanel(id);
  const returned = spec.mount(container, ctx);
  const cleanup = typeof returned === "function"
    ? returned
    : () => cleanups.forEach((fn) => fn());
  return { container, ctx, cleanup, spec, cleanups };
}

function countClass(root, className) {
  return root.findAll((node) => String(node.className ?? "").split(/\s+/).includes(className)).length;
}

function findButton(root, text) {
  return root.findAll((node) => node.tagName === "BUTTON")
    .find((button) => button.textContent.trim() === text);
}

async function triggerSearch(container) {
  const rows = await container.__panel.query("AAPL");
  container.__panel.setResults?.(rows);
  await flush();
}

beforeEach(() => {
  globalThis.localStorage = createStorage();
});

/* ---------------- 1. 注册完整性 ---------------- */

test("注册：15 个原生面板 id 全部存在且通过 validatePanel", () => {
  for (const id of NATIVE_IDS) {
    const spec = getPanel(id);
    assert.ok(spec, `缺少注册面板 ${id}`);
    const problems = validatePanel(spec);
    assert.deepEqual(problems, [], `${id} 规格校验失败：${problems.join("；")}`);
    assert.equal(spec.kind, "native");
    assert.equal(spec.title, PANEL_TITLES[id], `${id} 标题与契约不一致`);
    assert.ok(spec.size.w >= 1 && spec.size.h >= 2, `${id} 最小高度应为 2 行`);
    assert.ok(Array.isArray(spec.dataDeps) && spec.dataDeps.length > 0, `${id} 必须声明 dataDeps`);
  }
});

test("注册：requiresSymbol 仅作用于 5 个个股面板", () => {
  for (const id of NATIVE_IDS) {
    const spec = getPanel(id);
    assert.equal(spec.requiresSymbol, SYMBOL_PANELS.has(id), `${id} requiresSymbol 不正确`);
  }
});

/* ---------------- 2. 三态 ---------------- */

for (const [id, cfg] of Object.entries(OK_CASES)) {
  test(`ok 态：${id} 渲染关键数据`, async () => {
    const routes = cfg.routes ?? { [cfg.method]: cfg.payload };
    const { api } = createApi(routes);
    const { container } = mountPanel(id, { api, watchlist: cfg.watchlist ?? [] });
    await flush(50);
    if (cfg.search) await triggerSearch(container);
    const text = container.textContent;
    for (const fragment of cfg.text) {
      assert.ok(text.includes(fragment), `${id} 缺少关键文本「${fragment}」；实际：${text.slice(0, 200)}`);
    }
  });
}

for (const [id, cfg] of Object.entries(UNAVAILABLE_CASES)) {
  test(`unavailable 态：${id} 显式原因且不渲染指标/表格冒充值`, async () => {
    const routes = cfg.routes ?? { [cfg.method]: cfg.payload };
    const { api } = createApi(routes);
    const { container } = mountPanel(id, { api, watchlist: cfg.watchlist ?? [] });
    await flush(50);
    if (cfg.search) await triggerSearch(container);

    const text = container.textContent;
    assert.ok(text.includes(cfg.reason), `${id} 未显示原因「${cfg.reason}」；实际：${text.slice(0, 200)}`);
    // 缺口态不允许出现数据表或指标条（避免用 0/— 行冒充数值）。
    assert.equal(container.findAll((n) => n.tagName === "TABLE").length, 0, `${id} unavailable 不应渲染表格`);
    assert.equal(countClass(container, "cp-metric"), 0, `${id} unavailable 不应渲染指标条`);
    assert.equal(countClass(container, "cp-index-card"), 0, `${id} unavailable 不应渲染指数卡片`);
  });
}

for (const [id, cfg] of Object.entries(ERROR_CASES)) {
  test(`error 态：${id} 显示错误文案与重试入口`, async () => {
    const routes = cfg.routes ?? { [cfg.method]: new Error(cfg.message) };
    const { api } = createApi(routes);
    const { container } = mountPanel(id, { api, watchlist: cfg.watchlist ?? [] });
    await flush(50);
    if (cfg.search) await triggerSearch(container);

    assert.ok(container.textContent.includes(cfg.message), `${id} 缺少错误文案`);
    const retry = findButton(container, "重试");
    assert.ok(retry, `${id} 缺少重试按钮`);
  });
}

/* ---------------- 3. 交互 ---------------- */

test("交互：market.quotes 点击行调用 setSymbol 且参数正确", async () => {
  const { api, calls } = createApi({ quotes: FIXTURES.quotes });
  const setSymbolCalls = [];
  const { container } = mountPanel("market.quotes", {
    api, setSymbol: (next) => setSymbolCalls.push(next),
  });
  await flush();

  const tbody = container.find((node) => node.tagName === "TBODY");
  assert.ok(tbody, "行情表 tbody 未渲染");
  const row = tbody.children[0];
  assert.ok(row, "行情行未渲染");
  tbody.dispatch("click", { target: row.children[0] });

  assert.equal(setSymbolCalls.length, 1);
  assert.deepEqual(setSymbolCalls[0], { market: "US", symbol: "AAPL", name: "Apple Inc." });
  assert.ok(calls.some((c) => c.method === "quotes"));
});

test("交互：symbol.kline 切换周期后以新 limit 重新请求", async () => {
  const { api, calls } = createApi({ kline: FIXTURES.kline });
  const { container } = mountPanel("symbol.kline", { api });
  await flush(60);

  const initial = calls.filter((c) => c.method === "kline");
  assert.equal(initial.length, 1);
  assert.equal(initial[0].args[2].limit, 126, "默认 6M 应为 126 根上限");

  const button3m = container.findAll((n) => n.tagName === "BUTTON")
    .find((b) => b.textContent.trim() === "3月");
  assert.ok(button3m, "缺少 3月 周期按钮");
  button3m.dispatch("click");
  await flush(60);

  const after = calls.filter((c) => c.method === "kline");
  assert.ok(after.length >= 2, "切换周期应再次请求 kline");
  const last = after.at(-1);
  assert.equal(last.args[0], "US");
  assert.equal(last.args[1], "AAPL");
  assert.equal(last.args[2].limit, 63, "3M 应为 63 根上限");
});

test("交互：market.watchlist 空自选显示引导文案", async () => {
  const { api } = createApi({ quotes: FIXTURES.quotes });
  const { container } = mountPanel("market.watchlist", { api, watchlist: [] });
  await flush();
  const text = container.textContent;
  assert.ok(text.includes("暂无自选股"));
  assert.ok(text.includes("去行情表"));
  assert.ok(text.includes("加自选"));
});

test("交互：自选存在但行情缺失时保留行并标注行情不可用", async () => {
  const { api } = createApi({ quotes: { rows: [] } });
  const { container } = mountPanel("market.watchlist", {
    api,
    watchlist: [{ market: "US", symbol: "AAPL", name: "Apple Inc.", group: "默认分组" }],
  });
  await flush();
  const text = container.textContent;
  assert.ok(text.includes("AAPL"), "缺失行情不应删除自选行");
  assert.ok(text.includes("行情不可用"));
});

test("交互：无当前标的时 symbol.detail 给空态指引", async () => {
  const { api } = createApi({});
  const { container } = mountPanel("symbol.detail", { api, symbol: null });
  await flush();
  assert.ok(container.textContent.includes("未选择标的"));
  assert.ok(container.textContent.includes("在行情表"));
  assert.ok(container.textContent.includes("选择一只"));
});

test("交互：symbol.decision 数据不足时显式给出原因", async () => {
  const { api } = createApi({
    decision: {
      status: "insufficient_data", stance: "unknown", headline: "样本不足",
      reason: "日线只有 12 根，不足 60 根，无法给出结论", evidence: [], data_time: {},
    },
  });
  const { container } = mountPanel("symbol.decision", { api });
  await flush();
  assert.ok(container.textContent.includes("数据不足"));
  assert.ok(container.textContent.includes("日线只有 12 根"));
});

/* ---------------- 4. 清理与重入 ---------------- */

test("清理：market.quotes 卸载时 table.destroy 被调用", async () => {
  const { api } = createApi({ quotes: FIXTURES.quotes });
  const { container, cleanup } = mountPanel("market.quotes", { api });
  await flush();

  const table = container.__panel.table;
  assert.ok(table && typeof table.destroy === "function", "表格实例未挂载到 __panel");
  let destroys = 0;
  const original = table.destroy.bind(table);
  table.destroy = () => { destroys += 1; original(); };

  cleanup();
  assert.equal(destroys, 1, "卸载必须销毁行情表实例");
});

test("清理：同一容器重复 mount/unmount 3 次，每次都销毁且不报错", async () => {
  const { api } = createApi({ quotes: FIXTURES.quotes });
  const container = h("div");
  let totalDestroys = 0;

  for (let i = 0; i < 3; i += 1) {
    const cleanups = [];
    const ctx = {
      api, symbol: { market: "US", symbol: "AAPL" },
      setSymbol: () => {}, announce: () => {}, navigate: () => {},
      getState: () => ({ watchlist: [] }),
      registerCleanup: (fn) => cleanups.push(fn), refresh: () => {},
    };
    const spec = getPanel("market.quotes");
    const returned = spec.mount(container, ctx);
    await flush();
    const table = container.__panel.table;
    const original = table.destroy.bind(table);
    table.destroy = () => { totalDestroys += 1; original(); };

    const cleanup = typeof returned === "function" ? returned : () => cleanups.forEach((fn) => fn());
    cleanup();
    assert.equal(totalDestroys, i + 1, `第 ${i + 1} 次卸载应销毁表格`);
  }
});

/* ---------------- 5. 可执行命令提示 ---------------- */

test("命令：positions/portfolio/ops 不可用分支给出 inv-trend 命令", async () => {
  const cases = [
    ["positions.ledger", "positions", { status: "unavailable", reason: "缺快照" },
      "inv-trend positions snapshot --write"],
    ["portfolio.risk", "portfolio", { status: "unavailable", reason: "缺组合数据" },
      "inv-trend positions snapshot --write"],
    ["ops.health", "opsHealth", { status: "unavailable", reason: "缺心跳" },
      "inv-trend ops run-once --allow-empty"],
    ["ops.events", "opsEvents", { status: "unavailable", reason: "缺事件" },
      "inv-trend ops events --write"],
  ];

  for (const [id, method, payload, command] of cases) {
    const { api } = createApi({ [method]: payload });
    const { container } = mountPanel(id, { api });
    await flush();
    const text = container.textContent;
    assert.ok(text.includes(command), `${id} 应包含命令 ${command}，实际：${text}`);
    assert.ok(text.includes("inv-trend "), `${id} 命令前缀缺失`);
  }
});

test("持仓：摘要段不可用时显示原因而非 0", async () => {
  const { api } = createApi({
    decisionSummary: {
      status: "ok", as_of: "2026-12-24",
      market_state: { headline: "市场震荡", evidence: [] },
      positions: { status: "unavailable", reason: "持仓快照缺失" },
      watchlist: [],
    },
  });
  const { container } = mountPanel("cockpit.summary", { api });
  await flush();
  const text = container.textContent;
  assert.ok(text.includes("持仓不可用"));
  assert.ok(text.includes("持仓快照缺失"));
});

// ---------------------------------------------------------------- 组合风险形状归一
test("portfolio.risk：真实 /api/portfolio 形状（totals/rows/clusters、权重为百分数）也能渲染", async () => {
  const { normalizePortfolio } = await import("../app/cockpit/panels/native/positions.js");
  const real = {
    status: "ok",
    as_of: "2026-12-24",
    totals: { count: 2, notional: 198000, market_value: 204039.5, unrealized_pnl: 6039.5, largest_weight: 74.83, hhi: 0.6233 },
    rows: [
      { market: "A", symbol: "600519", name: "贵州茅台", qty: 100, avg_price: 1500, last_price: 1526.75, market_value: 152675, weight: 74.83, unrealized_pnl: 2675 },
      { market: "US", symbol: "AAPL", name: "Apple Inc.", qty: 150, avg_price: 320, last_price: 342.43, market_value: 51364.5, weight: 25.17, unrealized_pnl: 3364.5 },
    ],
    clusters: [{ name: "白酒Ⅱ", weight: 74.83, count: 1, symbols: ["600519"] }],
    drawdown: {},
    gaps: ["持仓快照未提供 equity_history 净值序列，无法计算回撤（不猜测）"],
  };
  const data = normalizePortfolio(real);
  assert.equal(data.positions.length, 2, "rows 要映射成 positions，否则面板会误判「当前无持仓组合」");
  assert.equal(data.positions[0].notional, 152675, "market_value 映射到 notional");
  assert.ok(Math.abs(data.positions[0].weight - 0.7483) < 1e-9, "百分数权重归一为分数");
  assert.deepEqual(data.concentration.by_cluster.map((c) => c.cluster), ["白酒Ⅱ"]);
  assert.ok(Math.abs(data.concentration.hhi - 0.6233) < 1e-9);
  assert.match(String(data.drawdown.reason), /equity_history/, "回撤缺失的原因来自 gaps 原文");
});

test("portfolio.risk：契约形状（positions/concentration）不被破坏", async () => {
  const { normalizePortfolio } = await import("../app/cockpit/panels/native/positions.js");
  const data = normalizePortfolio({
    status: "ok",
    positions: [{ market: "US", symbol: "AAPL", notional: 1000, weight: 0.5, unrealized_pnl: 10 }],
    concentration: { hhi: 0.5, by_cluster: [{ cluster: "科技", weight: 0.5 }], by_symbol_top5: [{ symbol: "AAPL", weight: 0.5 }] },
    drawdown: { current_pct: 0.03, peak: 1.1, trough: 1.0, limit_pct: 0.1 },
  });
  assert.equal(data.positions.length, 1);
  assert.equal(data.positions[0].weight, 0.5, "已经是分数就不再缩");
  assert.equal(data.concentration.hhi, 0.5);
  assert.equal(data.drawdown.current_pct, 0.03);
});
