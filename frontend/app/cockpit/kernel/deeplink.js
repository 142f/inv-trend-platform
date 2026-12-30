/**
 * 深链解析：`#/cockpit?layout=持仓&focus=positions.ledger&market=US&symbol=AAPL`
 *
 * 两件事必须成立：
 * 1. focus 指向的面板即使被隐藏/不在当前布局里，也要能定位到（自动显示 + 滚动 + 高亮）。
 * 2. 旧路由（`#/stock/US/AAPL`、`#/kline/...`、`#/watchlist`…）仍然可用，并且在这里
 *    有一条明确的等价深链映射，方便「复制工作台链接」。
 */
import { LEGACY_DEEPLINK, PRESET_NAMES } from "../contract.js";
import { addPanel, findPanel, showPanel } from "./layout.js";

const clean = (value) => (value === undefined || value === null ? "" : String(value).trim());
const upper = (value) => clean(value).toUpperCase();

/**
 * @returns {{layoutName:string|null, focus:string|null, market:string, symbol:string, problems:string[]}}
 */
export function resolveCockpitIntent(query = {}, isKnown = () => true) {
  const problems = [];
  const layoutName = clean(query.layout);
  if (layoutName && !PRESET_NAMES.includes(layoutName)) problems.push(`未知预设「${layoutName}」，按当前布局打开`);
  const focus = clean(query.focus);
  if (focus && !isKnown(focus)) problems.push(`未知面板「${focus}」，已忽略定位`);
  const market = upper(query.market);
  const symbol = clean(query.symbol);
  return {
    layoutName: PRESET_NAMES.includes(layoutName) ? layoutName : null,
    focus: focus && isKnown(focus) ? focus : null,
    market,
    symbol,
    problems,
  };
}

/** 旧路由 → 工作台意图（`#/kline/A/000001` 等老链接复制到 ?focus= 里的等价形式）。 */
export function legacyIntent(name, params = {}, query = {}) {
  const builder = LEGACY_DEEPLINK[name];
  if (!builder) return null;
  const intent = builder({ market: upper(params.market), symbol: clean(params.symbol), ...query });
  return {
    layoutName: intent.layout && PRESET_NAMES.includes(intent.layout) ? intent.layout : null,
    focus: intent.focus ?? null,
    market: upper(intent.market),
    symbol: clean(intent.symbol),
  };
}

export function buildCockpitHash({ layout, focus, market, symbol } = {}) {
  const params = new URLSearchParams();
  if (layout) params.set("layout", layout);
  if (focus) params.set("focus", focus);
  if (market) params.set("market", market);
  if (symbol) params.set("symbol", symbol);
  const qs = params.toString();
  return `#/cockpit${qs ? `?${qs}` : ""}`;
}

/**
 * 确保 focus 面板出现在布局里且可见；返回新布局（不修改入参）。
 * 面板未注册时原样返回——此时页面会给「该面板不可用」提示，而不是白屏。
 */
export function focusPanelInLayout(layout, focus, specs = new Map(), isKnown = () => true) {
  if (!focus || !isKnown(focus)) return layout;
  const existing = findPanel(layout, focus);
  if (!existing) {
    const spec = specs.get?.(focus) ?? null;
    if (!spec) return layout;
    return addPanel(layout, spec);
  }
  return existing.hidden ? showPanel(layout, focus) : layout;
}