/** 应用入口：主题初始化 → 拉取快照元数据 → 路由分发。 */
import { ROUTES } from "./core/constants.js";
import { api } from "./core/http.js";
import { h } from "./core/dom.js";
import { createRouter, parseHash } from "./core/router.js";
import { markEnd, markFirstInteractive, markStart } from "./core/perf.js";
import { applyTheme, readTheme, renderHeader } from "./components/app-header.js";
import { renderHelpDialog } from "./components/help-dialog.js";
import { installShortcuts } from "./components/shortcuts.js";
import { loadWatchlist } from "./core/watchlist-actions.js";
import { renderMarketHub } from "./pages/market-hub.js";
import { renderStockHub } from "./pages/stock-hub.js";
import { renderCockpit } from "./cockpit/cockpit.js";

const root = document.getElementById("app");
const live = document.getElementById("live");
const storage = globalThis.localStorage;

/** 屏幕阅读器播报：数据更新时把结论写入 aria-live 区域。 */
const announce = (message) => { if (live && message) live.textContent = message; };

/** 链接里的 ?theme= 优先于本地偏好，便于分享与截图。 */
const themeFromQuery = () => {
  const { query } = parseHash(globalThis.location.hash);
  return query.theme === "light" || query.theme === "dark" ? query.theme : null;
};

const state = {
  theme: applyTheme(themeFromQuery() ?? readTheme(storage), storage),
  meta: null,
  watchlist: loadWatchlist(storage),
  chartState: { period: "6M", indicators: ["MA"] },
};

const navigate = (hash) => { globalThis.location.hash = hash; };
/** 页面注册的清理函数（图表销毁等），在路由切换前统一执行。 */
let cleanups = [];
let router = null;
const help = renderHelpDialog();

function mountShell() {
  root.replaceChildren();
  root.append(renderHeader({
    current: globalThis.location.hash,
    theme: state.theme,
    onSearch: async (q) => (await api.search(q, 8)).rows ?? [],
    onSelect: (row) => navigate(`#/stock/${row.market}/${encodeURIComponent(row.symbol)}`),
    onToggleTheme: () => {
      state.theme = applyTheme(state.theme === "dark" ? "light" : "dark", storage);
      const themeBtn = root.querySelector(".app-header__aside button[title='切换深浅色']");
      if (themeBtn) {
        themeBtn.textContent = state.theme === "dark" ? "☾ 深色" : "☀ 浅色";
        themeBtn.setAttribute("aria-label", state.theme === "dark" ? "切换到浅色模式" : "切换到深色模式");
      }
      // 仅 K 线页需要随主题重绘 canvas；其他页面原地切换 CSS 变量，保留搜索输入、焦点与滚动位置
      if (globalThis.location.hash.startsWith("#/kline/")) router?.resolve();
    },
    onHelp: () => help.open(),
  }));
  const view = h("main", { id: "view", role: "main" });
  root.append(view, help.element);
  return view;
}

// 5 个旧路由统一收敛到 2 个合并工作台页面，保留旧链接自动兼容。
// 新增单页工作台 cockpit：把上述能力 + 策略面板收编成一页可拖拽排布的面板。
const PAGES = {
  cockpit: (view, ctx) => renderCockpit(view, { ...ctx, getState: () => state }),
  overview: (view, ctx) => renderMarketHub(view, ctx, { initialTab: ctx.query?.tab }),
  watchlist: (view, ctx) => renderMarketHub(view, ctx, { initialTab: "watchlist" }),
  search: (view, ctx) => renderMarketHub(view, ctx, { initialTab: "search" }),
  detail: (view, ctx) => renderStockHub(view, ctx, { initialTab: ctx.query?.tab }),
  kline: (view, ctx) => renderStockHub(view, ctx, { initialTab: "kline" }),
};

async function main() {
  if (!globalThis.location.hash) globalThis.location.hash = ROUTES.OVERVIEW;
  try { state.meta = await api.meta(); } catch { state.meta = null; }
  mountShell();
  router = createRouter({
    mount: async (route) => {
      for (const cleanup of cleanups.splice(0)) {
        try { cleanup(); } catch { /* 清理失败不影响下一页面 */ }
      }
      const view = document.getElementById("view");
      const ctx = {
        params: route.params, query: route.query, meta: state.meta, navigate, announce,
        watchlist: state.watchlist,
        setWatchlist: (next) => { state.watchlist = next; },
        chartState: state.chartState,
        setChartState: (next) => { state.chartState = next; },
        registerCleanup: (fn) => { cleanups.push(fn); },
      };
      const render = PAGES[route.name] ?? PAGES.overview;
      const startedAt = markStart(`page:${route.name}`);
      try {
        await render(view, ctx);
      } catch (error) {
        view.replaceChildren(h("div", { class: "page" }, h("div", { class: "error-box", text: "页面渲染失败：" + error.message })));
      }
      markEnd(`page:${route.name}`, startedAt);
      markFirstInteractive();
    },
  });
  installShortcuts({
    onHelp: () => (help.isOpen() ? help.close() : help.open()),
    onEscape: () => {
      help.close();
      const active = document.activeElement;
      if (active && active !== document.body && typeof active.blur === "function") active.blur();
    },
  });
}

main();
