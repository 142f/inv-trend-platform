/** 合并页：个股工作台（综合详情 + K 线与指标）。 */
import { h } from "../core/dom.js";
import { replaceQuery } from "../core/router.js";
import { renderDetail } from "./detail.js";
import { renderKline } from "./kline.js";

const TABS = [
  { key: "detail", label: "综合详情" },
  { key: "kline", label: "K 线与指标" },
];

const TAB_KEYS = new Set(TABS.map((t) => t.key));

export function resolveStockTab(tabHint, query = {}) {
  if (TAB_KEYS.has(tabHint)) return tabHint;
  if (TAB_KEYS.has(query?.tab)) return query.tab;
  return "detail";
}

export async function renderStockHub(mount, ctx, { initialTab } = {}) {
  const query = ctx.query ?? {};
  let activeTab = resolveStockTab(initialTab, query);
  let tabCleanups = [];
  const disposeTab = () => {
    for (const fn of tabCleanups.splice(0)) {
      try { fn(); } catch { /* 清理失败不影响切换 */ }
    }
  };
  ctx.registerCleanup?.(disposeTab);

  const shell = h("div", { class: "page" });
  const bar = h("div", { class: "card", style: "padding: var(--sp-2) var(--sp-4); display:flex; align-items:center; justify-content:space-between; gap: var(--sp-3);" });
  const seg = h("div", { class: "seg", role: "tablist", "aria-label": "个股工作台视图" });
  const back = h("a", { class: "btn btn--ghost", href: "#/overview", text: "← 返回工作台" });
  const body = h("div");
  bar.append(seg, back);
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
    replaceQuery({ tab: nextTab === "detail" ? undefined : nextTab });
    const tabCtx = {
      ...ctx,
      query: { ...(ctx.query ?? {}), tab: nextTab === "detail" ? undefined : nextTab },
      registerCleanup: (fn) => { tabCleanups.push(fn); },
    };
    if (nextTab === "kline") {
      await renderKline(body, tabCtx);
    } else {
      await renderDetail(body, tabCtx);
    }
  };

  await switchTab(activeTab);
}
