/** 合并页：市场工作台（行情总览 + 自选股 + 搜索）。 */
import { h } from "../core/dom.js";
import { replaceQuery } from "../core/router.js";
import { renderOverview } from "./overview.js";
import { renderWatchlist } from "./watchlist.js";
import { renderSearch } from "./search.js";

const TABS = [
  { key: "market", label: "行情总览" },
  { key: "watchlist", label: "自选股" },
  { key: "search", label: "搜索" },
];

const TAB_KEYS = new Set(TABS.map((t) => t.key));

export function resolveMarketTab(tabHint, query = {}) {
  if (TAB_KEYS.has(tabHint)) return tabHint;
  if (TAB_KEYS.has(query?.tab)) return query.tab;
  if (query?.q) return "search";
  return "market";
}

export async function renderMarketHub(mount, ctx, { initialTab } = {}) {
  const query = ctx.query ?? {};
  let activeTab = resolveMarketTab(initialTab, query);
  let tabCleanups = [];
  const disposeTab = () => {
    for (const fn of tabCleanups.splice(0)) {
      try { fn(); } catch { /* 清理失败不影响切换 */ }
    }
  };
  ctx.registerCleanup?.(disposeTab);

  const shell = h("div", { class: "page" });
  const bar = h("div", { class: "card", style: "padding: var(--sp-2) var(--sp-4);" });
  const seg = h("div", { class: "seg", role: "tablist", "aria-label": "市场工作台视图" });
  const body = h("div");
  bar.append(seg);
  shell.append(bar, body);
  mount.replaceChildren(shell);

  const paintTabs = () => {
    seg.replaceChildren(...TABS.map((tab) => h("button", {
      type: "button",
      role: "tab",
      "aria-selected": activeTab === tab.key ? "true" : "false",
      "aria-pressed": activeTab === tab.key ? "true" : "false",
      text: tab.label,
      onclick: () => switchTab(tab.key),
    })));
  };

  const switchTab = async (nextTab) => {
    if (!TAB_KEYS.has(nextTab)) return;
    activeTab = nextTab;
    paintTabs();
    disposeTab();
    replaceQuery({ tab: nextTab === "market" ? undefined : nextTab });
    const tabCtx = {
      ...ctx,
      query: { ...(ctx.query ?? {}), tab: nextTab === "market" ? undefined : nextTab },
      registerCleanup: (fn) => { tabCleanups.push(fn); },
    };
    if (nextTab === "watchlist") {
      await renderWatchlist(body, tabCtx);
    } else if (nextTab === "search") {
      await renderSearch(body, tabCtx);
    } else {
      await renderOverview(body, tabCtx);
    }
  };

  await switchTab(activeTab);
}
