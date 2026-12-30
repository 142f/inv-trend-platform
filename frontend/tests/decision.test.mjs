/** 决策卡 / 估值面板 / 首页今日结论：结论与缺失都必须如实渲染。 */
import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";
import { installDom, createStorage } from "./dom-shim.mjs";

installDom();

const { renderDecisionCard, renderTodaySummary } = await import("../app/components/decision-card.js");
const { renderValuationPanel } = await import("../app/components/valuation-panel.js");
const detail = await import("../app/pages/detail.js");
const overview = await import("../app/pages/overview.js");
const { h } = await import("../app/core/dom.js");

const CARD = {
  schema: "decision_card/v1", market: "A", symbol: "000001", name: "平安银行", as_of: "2026-12-24",
  status: "ok", stance: "bullish", stance_label: "趋势向上",
  headline: "趋势向上：可持有，回踩 SMA20 是加分位而不是追高位",
  action: "持有 / 等回踩",
  evidence: [
    { label: "收盘价", value: "12.06", conclusion: "站上 SMA20" },
    { label: "20 日动量", value: "+3.20%", conclusion: "动量为正" },
  ],
  trigger: "回踩 SMA20（11.80）不破且 20 日动量仍为正",
  invalidation: "收盘跌破 SMA50（11.20）转震荡",
  confidence: "medium",
  valuation_note: "PE 12.3 倍，位于美股全库第 20 百分位",
  data_time: { as_of: "2026-12-24", last_bar: "2026-12-24", bar_count: 250 },
  gaps: ["SMA200 不可用：长期趋势未参与判断"],
};

const UNKNOWN_CARD = {
  schema: "decision_card/v1", market: "A", symbol: "000002", status: "insufficient_data",
  stance: "unknown", stance_label: "无结论", headline: "日线只有 12 根，不足 60 根，无法给出结论",
  action: "无结论", evidence: [], confidence: "low", data_time: { as_of: null, last_bar: null, bar_count: 0 },
  gaps: ["样本不足：需要 ≥60 根日线，当前 12 根"],
};

const PANEL_OK = {
  schema: "fundamentals_panel/v1", market: "US", symbol: "AAPL", status: "ok",
  fields: [
    { key: "eps", label: "每股收益（TTM）", value: "8.98", raw: 8.98, text: null },
    { key: "dividend_per_share", label: "每股股息", value: "—", raw: null, text: "源未提供" },
  ],
  missing: ["dividend_per_share"],
  valuation: {
    status: "ok", pe: 38.13, pe_percentile: 64.2, percentile_scope: "美股全库横截面 164 只（PE 升序中位排名）",
    percentile_basis: "cross_section", median_pe: 24.1, premium_to_median_pct: 58.2, sample: 164, reason: null,
  },
  peers: {
    cheaper: [{ symbol: "PLD", market: "US", name: "Prologis", pe: 36.99 }],
    richer: [{ symbol: "NVDA", market: "US", name: "NVIDIA", pe: 80.2 }],
    basis: "美股全库按 PE 升序（非行业口径）",
  },
  data_time: { fiscal_end: "2026-09-26", filed: "2026-11-03", form: "10-K", as_of: "2026-12-24" },
  source: "SEC EDGAR companyfacts",
  source_url: "https://data.sec.gov/api/xbrl/companyfacts/CIK320193.json",
  gaps: ["无行业分类字段，同侪对比按美股全库而非同行业"],
  scope_note: "SEC EDGAR companyfacts 仅覆盖美股（US）；A 股 / 港股基本面数据源未接入",
};

const PANEL_NA = {
  schema: "fundamentals_panel/v1", market: "A", symbol: "000001", status: "unavailable",
  reason: "SEC EDGAR companyfacts 仅覆盖美股（US）；A 股 / 港股基本面数据源未接入；A 股基本面暂不可用",
  fields: [], missing: [], valuation: { status: "unavailable", reason: "无覆盖" },
  peers: { cheaper: [], richer: [], basis: null }, data_time: {},
  gaps: ["SEC EDGAR companyfacts 仅覆盖美股（US）；A 股 / 港股基本面数据源未接入；A 股基本面暂不可用"],
};

const META = { as_of: "2026-12-24", markets: { A: { as_of: "2026-12-24", source: "tencent" } } };
const QUOTE_DETAIL = {
  quote: { market: "A", symbol: "000001", name: "平安银行", close: 12.06, change: 0.1, change_pct: 0.84, open: 12, high: 12.1, low: 11.9, prev_close: 11.96, volume: 1000, turnover: 2000, currency: "CNY", price_digits: 2, as_of: "2026-12-24", source: "tencent" },
  stats: [{ label: "今开", value: "12.00" }], recent_closes: [11.9, 12.06], source: "tencent", data_gaps: [],
};
const BARS = Array.from({ length: 60 }, (_, i) => ({ date: `2026-10-${String((i % 28) + 1).padStart(2, "0")}`, close: 10 + i * 0.1, high: 10.2 + i * 0.1, low: 9.8 + i * 0.1, open: 10, volume: 100 }));

function stubFetch(routes) {
  globalThis.fetch = async (url) => {
    const path = String(url).split("?")[0];
    for (const [prefix, payload] of Object.entries(routes)) {
      if (path.startsWith(prefix)) return { ok: true, status: 200, json: async () => (typeof payload === "function" ? payload(url) : payload) };
    }
    return { ok: false, status: 404, json: async () => ({ detail: "not found" }) };
  };
}

beforeEach(() => {
  globalThis.localStorage = createStorage();
  globalThis.history = { replaceState: () => {} };
});

test("决策卡：结论、依据、触发/失效、数据时间全部可见", () => {
  const node = renderDecisionCard(CARD);
  const text = node.textContent;
  assert.match(text, /趋势向上：可持有/);
  assert.match(text, /持有 \/ 等回踩/);
  assert.match(text, /回踩 SMA20（11\.80）/);
  assert.match(text, /收盘跌破 SMA50（11\.20）/);
  assert.match(text, /250 根/);
  assert.match(text, /PE 12\.3 倍/);
  const items = node.findAll((n) => n.className === "decision__ev")[0];
  assert.equal(items.children.length, 2);
});

test("决策卡：样本不足时明确写「无结论」，不出现方向词", () => {
  const text = renderDecisionCard(UNKNOWN_CARD).textContent;
  assert.match(text, /不足 60 根，无法给出结论/);
  assert.match(text, /无结论/);
  assert.match(text, /样本不足/);
  assert.doesNotMatch(text, /趋势向上|趋势转弱/);
});

test("估值面板：分位、同侪、财务期与缺口都渲染", () => {
  const text = renderValuationPanel(PANEL_OK).textContent;
  assert.match(text, /64\.2%/);
  assert.match(text, /中位 PE 24\.1 倍/);
  assert.match(text, /PLD/);
  assert.match(text, /NVDA/);
  assert.match(text, /10-K 2026-11-03/);
  // 缺失字段显示「—」，完整原因放在 title 里，避免把长文案塞进数值格
  const missingCells = renderValuationPanel(PANEL_OK).findAll((node) => node.getAttribute("title") === "源未提供");
  assert.ok(missingCells.length >= 1, "缺失字段应带「源未提供」说明");
  assert.match(text, /无行业分类字段/);
});

test("估值面板：A 股无覆盖时写明缺口，不显示数值", () => {
  const text = renderValuationPanel(PANEL_NA).textContent;
  assert.match(text, /基本面不可用/);
  assert.match(text, /仅覆盖美股/);
  assert.match(text, /不是 0/);
  assert.doesNotMatch(text, /百分位/);
});

test("今日结论：市场状态 + 持仓 + 自选三段齐全", () => {
  const node = renderTodaySummary({
    as_of: "2026-12-24",
    market_state: {
      stance: "bullish", stance_label: "趋势向上",
      headline: "市场偏多：7 个指数里 4 个站上 20 日均线，全市场上涨家数占比 77.3%",
      evidence: [{ label: "指数站上 20 日均线", value: "4/7", conclusion: "占比 57.1%" }],
      gaps: [],
    },
    positions: {
      status: "ok", reason: null,
      positions: [{ market: "A", symbol: "000001", qty: 1000, avg_price: 11.2, unrealized_pnl: 860 }],
      summary: {}, gaps: [],
    },
    watchlist: [{ market: "US", symbol: "AAPL", name: "Apple", stance: "bearish", stance_label: "趋势转弱", headline: "趋势转弱：不参与", action: "回避 / 减仓" }],
    disclaimer: "规则化结论，仅研究用途，不构成投资建议",
  });
  const text = node.textContent;
  assert.match(text, /今日结论（3 分钟看完）/);
  assert.match(text, /市场偏多/);
  assert.match(text, /000001/);
  assert.match(text, /1000 股 @ 11\.2/);
  assert.match(text, /AAPL/);
  assert.match(text, /趋势转弱/);
  assert.match(text, /不构成投资建议/);
});

test("今日结论：持仓不可用时写原因而不是「无持仓」", () => {
  const text = renderTodaySummary({
    market_state: { stance: "unknown", headline: "无结论：市场状态不可用", evidence: [], gaps: ["指数日线缺失"] },
    positions: { status: "unavailable", reason: "持仓台账模块不可用", positions: [], gaps: [] },
    watchlist: [],
  }).textContent;
  assert.match(text, /持仓不可用：持仓台账模块不可用/);
  assert.match(text, /自选为空/);
  assert.match(text, /无结论：市场状态不可用/);
  assert.doesNotMatch(text, /当前没有未平仓持仓/);
});

test("今日结论：空台账显示「台账已加载但无持仓」", () => {
  const text = renderTodaySummary({
    market_state: { stance: "neutral", headline: "市场中性的", evidence: [], gaps: [] },
    positions: { status: "empty", reason: "台账已加载，当前没有未平仓持仓", positions: [], gaps: [] },
    watchlist: [],
  }).textContent;
  assert.match(text, /台账已加载，当前没有未平仓持仓/);
});

test("详情页：决策卡在价格头之后、估值面板在关键指标之前", async () => {
  stubFetch({
    "/api/quotes/A/000001": QUOTE_DETAIL,
    "/api/indicators/A/000001": { market: "A", symbol: "000001", as_of: "2026-12-24", bar_count: 250, trend_score: 60, warmup_ok: true, missing: [], groups: [] },
    "/api/kline/A/000001": { market: "A", symbol: "000001", adjust: "qfq", source: "tencent", as_of: "2026-12-24", bars: BARS },
    "/api/decision/A/000001": CARD,
    "/api/fundamentals/A/000001": PANEL_NA,
  });
  const mount = h("div");
  await detail.renderDetail(mount, { params: { market: "A", symbol: "000001" }, meta: META, watchlist: [], setWatchlist: () => {}, announce: () => {}, registerCleanup: () => {} });
  const text = mount.textContent;
  assert.match(text, /决策卡：现在该做什么/);
  assert.match(text, /趋势向上：可持有/);
  assert.match(text, /估值与基本面/);
  assert.match(text, /基本面不可用/);
  const cards = mount.findAll((n) => n.tagName === "SECTION");
  const titles = cards.map((node) => node.textContent.slice(0, 12));
  const decisionIndex = titles.findIndex((title) => title.includes("决策卡"));
  const valuationIndex = titles.findIndex((title) => title.includes("估值与基本面"));
  const statsIndex = titles.findIndex((title) => title.includes("关键指标"));
  assert.ok(decisionIndex >= 0 && valuationIndex > decisionIndex, `决策卡应早于估值面板: ${titles.join(" | ")}`);
  assert.ok(statsIndex > valuationIndex, `估值面板应早于关键指标: ${titles.join(" | ")}`);
});

test("详情页：决策接口失败时显性报错，不默认给方向", async () => {
  stubFetch({
    "/api/quotes/A/000001": QUOTE_DETAIL,
    "/api/indicators/A/000001": { groups: [], warmup_ok: true, missing: [] },
    "/api/kline/A/000001": { bars: BARS, adjust: "qfq", source: "tencent" },
  });
  const mount = h("div");
  await detail.renderDetail(mount, { params: { market: "A", symbol: "000001" }, meta: META, watchlist: [], setWatchlist: () => {}, announce: () => {}, registerCleanup: () => {} });
  const text = mount.textContent;
  assert.match(text, /决策结论加载失败（不给结论，而不是默认看多）/);
  assert.match(text, /基本面加载失败/);
});

test("首页：今日结论走 /api/decision/summary 并带上自选代码", async () => {
  let captured = null;
  stubFetch({
    "/api/quotes": { as_of: "2026-12-24", rows: [], indices: [], total: 0, matched_total: 0, returned: 0, limit: 200, truncated: false },
    "/api/references/chinext-dividend-ratio": { ratio: null, advice: "快照未收录" },
    "/api/decision/summary": (url) => {
      captured = String(url);
      return {
        as_of: "2026-12-24",
        market_state: { stance: "neutral", headline: "市场中性：3 个指数里 2 个站上 20 日均线", evidence: [], gaps: [] },
        watchlist: [{ market: "US", symbol: "AAPL", stance: "bearish", stance_label: "趋势转弱", headline: "趋势转弱" }],
        positions: { status: "empty", reason: "台账已加载，当前没有未平仓持仓", positions: [], gaps: [] },
      };
    },
  });
  const mount = h("div");
  await overview.renderOverview(mount, {
    meta: META, navigate: () => {}, announce: () => {}, registerCleanup: () => {},
    watchlist: [{ market: "US", symbol: "AAPL", name: "Apple" }, { market: "A", symbol: "000001", name: "平安银行" }],
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.ok(captured?.includes("symbols=US%3AAAPL%2CA%3A000001") || captured?.includes("symbols=US:AAPL,A:000001"), `应携带自选代码: ${captured}`);
  const text = mount.textContent;
  assert.match(text, /今日结论（3 分钟看完）/);
  assert.match(text, /市场中性/);
  assert.match(text, /AAPL/);
});