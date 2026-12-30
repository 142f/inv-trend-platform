/**
 * 单页工作台（cockpit）唯一契约：面板规格、布局模型、策略结果结构。
 *
 * 这里只放「形状」不放「实现」：内核（kernel/*）、面板（panels/*）、策略适配器
 * （strategies/*）都必须按本文件的字段读写，任何一方私自加字段都会在
 * `frontend/tests/cockpit-*.test.mjs` 里被契约测试拦下。
 *
 * 三条硬规则：
 * 1. 面板 id 一旦发布就不能改（布局文件、深链、localStorage 都靠它定位）。
 * 2. 缺数据必须是 `status: "unavailable"` + `gaps`，禁止用 0 / 空数组假装有值。
 * 3. 新增面板只能「注册」，不能改内核：内核不认识任何具体面板 id。
 */

/** 布局版本号：结构变更时 +1，并在 storage.js 里写迁移。 */
export const LAYOUT_VERSION = 1;

/** 网格列数：12 列栅格，面板宽度 1..12，高度以 44px 行为单位。 */
export const GRID_COLUMNS = 12;
export const ROW_HEIGHT_PX = 44;
export const MIN_PANEL = Object.freeze({ w: 3, h: 2 });
export const DEFAULT_PANEL_SIZE = Object.freeze({ w: 6, h: 3 });

/** localStorage 键：布局集合（多预设 + 当前选中）。 */
export const STORAGE_KEY = "inv.cockpit.layouts.v1";

/** 面板分组（决定「添加面板」菜单的排版，不影响功能）。 */
export const PANEL_GROUPS = Object.freeze([
  "今日", "行情", "个股", "持仓", "运维", "策略",
]);

/** 策略结果的四种状态；除 ok 外页面一律显示原因，不显示数字。 */
export const STRATEGY_STATUS = Object.freeze(["ok", "insufficient_data", "unavailable", "error"]);

/**
 * 面板规格。
 * @typedef {Object} PanelSpec
 * @property {string} id            唯一 id，例：`symbol.kline`
 * @property {string} title         面板标题栏文字
 * @property {string} group         PANEL_GROUPS 之一
 * @property {"native"|"strategy"} kind
 * @property {{w:number,h:number}} size
 * @property {{w:number,h:number}} [minSize]
 * @property {string[]} dataDeps    依赖的 API 路径（用于「数据依赖」提示与离线判定）
 * @property {boolean} [requiresSymbol] 是否需要「当前标的」
 * @property {string} [strategyId]  kind=strategy 时对应的注册表策略 id
 * @property {(container: HTMLElement, ctx: PanelContext) => (void|Function)} mount
 */

/**
 * 面板运行时上下文，由内核注入；面板不得直接读 location / localStorage。
 * @typedef {Object} PanelContext
 * @property {object} api            core/http.js 的 api 门面
 * @property {{market:string,symbol:string,name?:string}} symbol 当前标的
 * @property {(next:{market?:string,symbol?:string,name?:string}) => void} setSymbol
 * @property {(hash:string) => void} navigate
 * @property {(message:string) => void} announce
 * @property {() => object} getState   只读应用状态（meta/watchlist/chartState）
 * @property {(fn:Function) => void} registerCleanup 面板卸载时执行
 * @property {() => void} refresh     请求面板自身重绘（用于「重试」按钮）
 */

/**
 * 布局模型（持久化单位）。
 * @typedef {Object} LayoutPanel
 * @property {string} id
 * @property {number} w
 * @property {number} h
 * @property {boolean} [collapsed]
 * @property {boolean} [hidden]      hidden 的面板保留在布局里，可从「隐藏面板」恢复
 *
 * @typedef {Object} Layout
 * @property {number} version
 * @property {string} name
 * @property {LayoutPanel[]} panels  顺序即视觉顺序（单列流式 + 栅格宽度）
 * @property {string} updatedAt
 */

/**
 * 策略注册表条目（后端 `config/策略注册表_v1.json` 与 `/api/strategies` 同构）。
 * @typedef {Object} StrategyMeta
 * @property {string} id
 * @property {string} name
 * @property {string} version
 * @property {string} timeframe        例：`D1`
 * @property {string} category         例：`趋势 / 突破 / 组合`
 * @property {string} description
 * @property {string} engine           计算引擎（人读，例：`core.在线策略_v1`）
 * @property {{key:string,label:string,type:string,default:any,min?:number,max?:number,options?:string[]}[]} params
 * @property {string[]} dataDeps
 * @property {boolean} requiresSymbol
 */

/**
 * 策略求值结果：后端 `/api/strategies/{id}/evaluate` 与前端示例适配器共用。
 * @typedef {Object} StrategyResult
 * @property {StrategyMeta} strategy
 * @property {{market:string,symbol:string,name?:string}} target
 * @property {"ok"|"insufficient_data"|"unavailable"|"error"} status
 * @property {string|null} reason
 * @property {string|null} as_of
 * @property {-1|0|1|null} direction
 * @property {string} headline
 * @property {{weight:number|null,stop:number|null,qty:number|null,basis:string}|null} position_hint
 * @property {{label:string,value:string,unit?:string,tone?:"up"|"down"|"flat"}[]} metrics
 * @property {string[]} evidence
 * @property {{label:string,points:{x:string,y:number}[]}[]|null} series
 * @property {string[]} gaps
 * @property {{engine?:string,cost_model?:string,elapsed_ms?:number}} [compute]
 */

/** 深链：`#/cockpit?layout=盯盘&focus=symbol.kline&market=US&symbol=AAPL`。 */
export const COCKPIT_ROUTE = "#/cockpit";

/** 旧路由 → 工作台等价深链（保证旧链接「打开就能定位」）。 */
export const LEGACY_DEEPLINK = Object.freeze({
  overview: (q = {}) => ({ focus: "cockpit.summary", layout: "盯盘", ...q }),
  watchlist: () => ({ focus: "market.watchlist", layout: "盯盘" }),
  search: () => ({ focus: "market.search", layout: "研究" }),
  detail: ({ market, symbol } = {}) => ({ focus: "symbol.detail", market, symbol }),
  kline: ({ market, symbol } = {}) => ({ focus: "symbol.kline", market, symbol, layout: "复盘" }),
});

/** 面板 id → 旧路由（面板标题栏的「在新窗口打开」用）。 */
export const PANEL_LEGACY_PATH = Object.freeze({
  "cockpit.summary": "#/overview",
  "market.indices": "#/overview",
  "market.breadth": "#/overview",
  "market.quotes": "#/overview",
  "market.watchlist": "#/watchlist",
  "market.search": "#/search",
  "symbol.detail": (s) => (s?.market && s?.symbol ? `#/stock/${encodeURIComponent(s.market)}/${encodeURIComponent(s.symbol)}` : "#/overview"),
  "symbol.kline": (s) => (s?.market && s?.symbol ? `#/kline/${encodeURIComponent(s.market)}/${encodeURIComponent(s.symbol)}` : "#/overview"),
});

/** 内置预设：id 即布局名，面板列表按视觉顺序排列。 */
export const PRESETS = Object.freeze({
  盯盘: [
    { id: "cockpit.summary", w: 12, h: 4 },
    { id: "market.indices", w: 12, h: 3 },
    { id: "symbol.decision", w: 6, h: 4 },
    { id: "symbol.kline", w: 6, h: 5 },
    { id: "market.quotes", w: 8, h: 4 },
    { id: "market.watchlist", w: 4, h: 4 },
    { id: "ops.health", w: 4, h: 3 },
    { id: "strategy.turtle", w: 4, h: 4 },
    { id: "strategy.trend_decision", w: 4, h: 4 },
  ],
  复盘: [
    { id: "cockpit.summary", w: 12, h: 4 },
    { id: "symbol.kline", w: 8, h: 6 },
    { id: "symbol.indicators", w: 4, h: 4 },
    { id: "strategy.ema", w: 4, h: 4 },
    { id: "strategy.portfolio_backtest", w: 6, h: 4 },
    { id: "ops.events", w: 6, h: 4 },
  ],
  持仓: [
    { id: "cockpit.summary", w: 12, h: 4 },
    { id: "positions.ledger", w: 7, h: 5 },
    { id: "portfolio.risk", w: 5, h: 5 },
    { id: "symbol.kline", w: 8, h: 5 },
    { id: "symbol.decision", w: 4, h: 5 },
  ],
  研究: [
    { id: "market.search", w: 4, h: 3 },
    { id: "symbol.detail", w: 8, h: 5 },
    { id: "symbol.fundamentals", w: 6, h: 4 },
    { id: "symbol.decision", w: 6, h: 4 },
    { id: "strategy.trend_decision", w: 6, h: 4 },
    { id: "strategy.example", w: 6, h: 4 },
  ],
  全部: [
    { id: "cockpit.summary", w: 12, h: 4 },
    { id: "market.indices", w: 12, h: 3 },
    { id: "market.breadth", w: 6, h: 3 },
    { id: "market.quotes", w: 6, h: 3 },
    { id: "market.watchlist", w: 6, h: 3 },
    { id: "market.search", w: 6, h: 3 },
    { id: "symbol.detail", w: 6, h: 4 },
    { id: "symbol.kline", w: 6, h: 5 },
    { id: "symbol.decision", w: 6, h: 4 },
    { id: "symbol.fundamentals", w: 6, h: 4 },
    { id: "symbol.indicators", w: 4, h: 4 },
    { id: "positions.ledger", w: 8, h: 4 },
    { id: "portfolio.risk", w: 4, h: 4 },
    { id: "ops.health", w: 4, h: 3 },
    { id: "ops.events", w: 8, h: 3 },
    { id: "strategy.trend_decision", w: 6, h: 4 },
    { id: "strategy.turtle", w: 6, h: 4 },
    { id: "strategy.ema", w: 6, h: 4 },
    { id: "strategy.portfolio_backtest", w: 6, h: 4 },
    { id: "strategy.example", w: 6, h: 4 },
  ],
});

export const PRESET_NAMES = Object.freeze(Object.keys(PRESETS));

/** 面板显示名（标题栏兜底用，registry 里可覆盖）。 */
export const PANEL_TITLES = Object.freeze({
  "cockpit.summary": "今日结论",
  "market.indices": "指数卡片",
  "market.breadth": "涨跌家数",
  "market.quotes": "行情表",
  "market.watchlist": "自选股",
  "market.search": "搜索",
  "symbol.detail": "个股详情",
  "symbol.kline": "K 线",
  "symbol.indicators": "指标通过率",
  "symbol.decision": "决策卡",
  "symbol.fundamentals": "估值与基本面",
  "positions.ledger": "持仓台账",
  "portfolio.risk": "组合与风险",
  "ops.health": "运维健康",
  "ops.events": "告警与事件",
  "strategy.trend_decision": "策略 · 趋势决策",
  "strategy.turtle": "策略 · 海龟突破",
  "strategy.ema": "策略 · EMA 趋势",
  "strategy.portfolio_backtest": "策略 · 组合回放",
  "strategy.example": "策略 · 示例（波动率目标）",
});