/** 工作台页面装配测试：预设切换、添加/隐藏、深链定位、持久化、导入导出、标的联动。 */
import test from "node:test";
import assert from "node:assert/strict";

import { installDom, createStorage } from "./dom-shim.mjs";

const dom = installDom({ hash: "#/cockpit" });

const contract = await import("../app/cockpit/contract.js");
const { renderCockpit } = await import("../app/cockpit/cockpit.js");
const registry = await import("../app/cockpit/kernel/registry.js");
const layoutMod = await import("../app/cockpit/kernel/layout.js");

const flush = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

/** 通用 api 桩：默认「不可用」，个别端点给最小可用形状（只验证装配，不验证取数）。 */
function makeApi(overrides = {}) {
  const calls = [];
  const base = {
    meta: async () => ({ as_of: "2026-12-24", markets: {} }),
    quotes: async (query) => ({ as_of: "2026-12-24", rows: [], indices: [], total: 0, matched_total: 0, truncated: false, query }),
    search: async () => ({ query: "", rows: [] }),
    decisionSummary: async () => ({ as_of: "2026-12-24", market_state: null, watchlist: [], positions: { status: "unavailable", reason: "未生成持仓快照", positions: [], gaps: [] } }),
    cockpitBootstrap: async () => ({ as_of: "2026-12-24", indices: [], quotes: { rows: [], total: 0, truncated: false }, strategies: [], ops: {}, portfolio: { status: "unavailable" } }),
    positions: async () => ({ status: "unavailable", reason: "尚未生成持仓快照：运行 `inv-trend positions snapshot --write`", positions: [], summary: {}, gaps: [] }),
    portfolio: async () => ({ status: "unavailable", reason: "没有持仓快照", rows: [], clusters: [], totals: {}, drawdown: { status: "unavailable", reason: "无净值历史" }, gaps: [] }),
    opsHealth: async () => ({ status: "unavailable", reason: "先运行 `inv-trend ops run-once --allow-empty`", tasks: [] }),
    opsEvents: async () => ({ status: "unavailable", reason: "先运行 `inv-trend ops events --write`", rows: [] }),
    strategies: async () => ({ rows: [] }),
    strategyEvaluate: async () => ({ status: "unavailable", reason: "stub", strategy: {}, target: {}, metrics: [], evidence: [], gaps: [] }),
    quote: async () => ({ quote: { market: "A", symbol: "600519", name: "贵州茅台", price: 1500 }, stats: [], recent_closes: [] }),
    indicators: async () => ({ market: "A", symbol: "600519", trend_score: 3, warmup_ok: true, groups: [], missing: [] }),
    kline: async () => ({ market: "A", symbol: "600519", bars: [], as_of: "2026-12-24" }),
    decision: async () => ({ status: "insufficient_data", reason: "K 线不足 60 根", market: "A", symbol: "600519" }),
    fundamentals: async () => ({ status: "unavailable", reason: "SEC EDGAR 仅覆盖美股", market: "A", symbol: "600519" }),
    chinextDividendRatio: async () => ({ status: "unavailable" }),
  };
  const merged = { ...base, ...overrides };
  return new Proxy(merged, {
    get(target, key) {
      if (key in target) return (...args) => { calls.push([key, args]); return target[key](...args); };
      return async () => { calls.push([key, []]); return { status: "unavailable", reason: `未桩：${String(key)}`, rows: [] }; };
    },
  }) && Object.assign(new Proxy(merged, {}), {});
}

function makeCtx(overrides = {}) {
  const watchlist = [{ market: "A", symbol: "600519", name: "贵州茅台" }];
  const meta = { as_of: "2026-12-24", markets: {} };
  const navigations = [];
  const announcements = [];
  const cleanups = [];
  const ctx = {
    params: {}, query: {}, meta, watchlist, chartState: { period: "6M", indicators: ["MA"] },
    navigate: (hash) => navigations.push(hash),
    announce: (message) => announcements.push(message),
    registerCleanup: (fn) => cleanups.push(fn),
    getState: () => ({ meta, watchlist, chartState: { period: "6M", indicators: ["MA"] } }),
    ...overrides,
  };
  return { ctx, navigations, announcements, cleanups };
}

function mountHost() {
  const host = dom.createElement("div");
  host.setAttribute("id", "view");
  return host;
}

test("cockpit: 默认按「盯盘」预设装配，20 个面板全部来自注册表", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  const ids = globalThis.__cockpit.panels().map((panel) => panel.id);
  assert.equal(ids.length, 20, "15 原生 + 5 策略");
  const layout = globalThis.__cockpit.getLayout();
  assert.deepEqual(layout.panels.map((panel) => panel.id), contract.PRESETS.盯盘.map((panel) => panel.id));
  assert.equal(globalThis.__cockpit.getSymbol().symbol, "600519", "默认带第一个自选标的");
  await flush();
});

test("cockpit: 切换预设会整体换布局并保存选中项", async () => {
  const storage = createStorage();
  globalThis.localStorage = storage;
  const host = mountHost();
  const { ctx } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  globalThis.__cockpit.preset("持仓");
  const layout = globalThis.__cockpit.getLayout();
  assert.deepEqual(layout.panels.map((panel) => panel.id), contract.PRESETS.持仓.map((panel) => panel.id));
  const store = JSON.parse(storage.getItem(contract.STORAGE_KEY));
  assert.equal(store.active, "持仓");
  await flush();
});

test("cockpit: 添加/隐藏/恢复面板与折叠都走同一套 reducer", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  const before = globalThis.__cockpit.getLayout().panels.length;
  globalThis.__cockpit.action({ type: "hide", id: "market.quotes" });
  assert.equal(globalThis.__cockpit.getLayout().panels.length, before, "隐藏不删除面板");
  assert.deepEqual(globalThis.__cockpit.hidden(), ["market.quotes"]);
  globalThis.__cockpit.action({ type: "show", id: "market.quotes" });
  assert.deepEqual(globalThis.__cockpit.hidden(), []);

  globalThis.__cockpit.action({ type: "add", id: "symbol.indicators" });
  const ids = globalThis.__cockpit.getLayout().panels.map((panel) => panel.id);
  assert.ok(ids.includes("symbol.indicators"));
  const dup = globalThis.__cockpit.getLayout().panels.filter((panel) => panel.id === "symbol.indicators").length;
  assert.equal(dup, 1, "重复添加不产生第二个");

  globalThis.__cockpit.action({ type: "toggleCollapse", id: "symbol.kline" });
  const collapsed = globalThis.__cockpit.getLayout().panels.find((panel) => panel.id === "symbol.kline");
  assert.equal(collapsed.collapsed, true);
  await flush();
});

test("cockpit: 深链 focus 会定位到面板（即使预设里没有/被隐藏）", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx } = makeCtx({ query: { layout: "盯盘", focus: "symbol.fundamentals", market: "us", symbol: "AAPL" } });
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  const layout = globalThis.__cockpit.getLayout();
  assert.ok(layout.panels.some((panel) => panel.id === "symbol.fundamentals"), "focus 面板被补进布局");
  assert.equal(layout.name, "盯盘");
  assert.deepEqual(globalThis.__cockpit.getSymbol(), { market: "US", symbol: "AAPL" });
  await flush();
});

test("cockpit: 布局持久化后重新进入能恢复（含自定义名字）", async () => {
  const storage = createStorage();
  globalThis.localStorage = storage;
  let host = mountHost();
  let first = makeCtx();
  await renderCockpit(host, { ...first.ctx, getState: first.ctx.getState, api: makeApi() });
  globalThis.__cockpit.action({ type: "hide", id: "market.watchlist" });
  globalThis.__cockpit.save();

  // 模拟刷新：新容器 + 同一 storage
  host = mountHost();
  const second = makeCtx();
  await renderCockpit(host, { ...second.ctx, getState: second.ctx.getState, api: makeApi() });
  assert.deepEqual(globalThis.__cockpit.hidden(), ["market.watchlist"], "隐藏状态被恢复");
  await flush();
});

test("cockpit: 导出/导入 JSON 往返，坏 JSON 只提示不改布局", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  globalThis.__cockpit.action({ type: "hide", id: "market.indices" });
  const exported = globalThis.__cockpit.exportJson();
  const parsed = JSON.parse(exported);
  assert.ok(parsed.panels.some((panel) => panel.id === "market.indices" && panel.hidden === true));

  const before = globalThis.__cockpit.getLayout().panels.map((panel) => panel.id);
  assert.equal(globalThis.__cockpit.importJson("{坏 JSON"), false, "坏 JSON 必须失败");
  assert.deepEqual(globalThis.__cockpit.getLayout().panels.map((panel) => panel.id), before, "失败不得改动布局");

  const okPayload = JSON.stringify({ version: 1, name: "导入布局", panels: [{ id: "market.quotes", w: 12, h: 4 }] });
  assert.equal(globalThis.__cockpit.importJson(okPayload), true);
  assert.deepEqual(globalThis.__cockpit.getLayout().panels.map((panel) => panel.id), ["market.quotes"]);
  assert.equal(globalThis.__cockpit.getLayout().name, "导入布局");
  await flush();
});

test("cockpit: 标的切换只重挂需要标的的面板，并同步到 hash", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx, navigations } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  const before = globalThis.__cockpit.getSymbol();
  globalThis.__cockpit.setSymbol({ market: "US", symbol: "AAPL" });
  assert.deepEqual(globalThis.__cockpit.getSymbol(), { market: "US", symbol: "AAPL" });
  assert.deepEqual(before, { market: "A", symbol: "600519" });
  assert.equal(navigations.length, 0, "setSymbol 用 replaceQuery，不该整页跳转");
  await flush();
});

test("cockpit: 布局动作在 node 里可重放，且卸载时不残留清理函数", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx, cleanups } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  globalThis.__cockpit.action({ type: "move", id: "symbol.kline", toIndex: 0 });
  assert.equal(globalThis.__cockpit.getLayout().panels[0].id, "symbol.kline");
  globalThis.__cockpit.action({ type: "resize", id: "symbol.kline", w: 12, h: 6 });
  const kline = globalThis.__cockpit.getLayout().panels.find((panel) => panel.id === "symbol.kline");
  assert.deepEqual([kline.w, kline.h], [12, 6]);

  assert.equal(cleanups.length, 1, "页面只注册一个总清理函数");
  cleanups[0]();
  await flush();
});

test("cockpit: 未注册面板 id 不出现在布局里（导入时被跳过）", async () => {
  globalThis.localStorage = createStorage();
  const host = mountHost();
  const { ctx } = makeCtx();
  await renderCockpit(host, { ...ctx, getState: ctx.getState, api: makeApi() });

  const payload = JSON.stringify({ version: 1, name: "含幽灵面板", panels: [{ id: "market.quotes" }, { id: "ghost.panel" }] });
  assert.equal(globalThis.__cockpit.importJson(payload), true);
  const ids = globalThis.__cockpit.getLayout().panels.map((panel) => panel.id);
  assert.deepEqual(ids, ["market.quotes"]);
  assert.equal(registry.hasPanel("ghost.panel"), false);
  assert.equal(layoutMod.validateLayout(globalThis.__cockpit.getLayout()).length, 0);
  await flush();
});