/**
 * cockpit.summary：今日结论。
 * 取数：api.decisionSummary(watchlist 前 8 + 当前标的)。
 * 复用 renderTodaySummary；持仓段缺失由该组件显式显示「不可用 + 原因」，不补 0。
 */
import { registerPanel } from "../../kernel/registry.js";
import { h } from "../../../core/dom.js";
import { renderTodaySummary } from "../../../components/decision-card.js";
import { panelGaps } from "../shared.js";
import { makeRuntime, normalizeEntry, entryKey, unavailableView } from "./util.js";

function summarySymbols(ctx) {
  const state = ctx?.getState?.() ?? {};
  const watchlist = Array.isArray(state.watchlist) ? state.watchlist : [];
  const seen = new Set();
  const entries = [];
  const push = (raw) => {
    const entry = normalizeEntry(raw);
    if (!entry) return;
    const key = entryKey(entry);
    if (seen.has(key)) return;
    seen.add(key);
    entries.push(entry);
  };
  watchlist.slice(0, 8).forEach(push);
  if (ctx?.symbol?.market && ctx?.symbol?.symbol) push(ctx.symbol);
  return entries;
}

registerPanel({
  id: "cockpit.summary",
  title: "今日结论",
  group: "今日",
  kind: "native",
  size: { w: 12, h: 4 },
  dataDeps: ["/decision/summary"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在计算今日结论…");
      const entries = summarySymbols(ctx);
      try {
        const symbols = entries.map((e) => `${e.market}:${e.symbol}`);
        const summary = await ctx.api.decisionSummary(symbols, { signal: rt.signal });
        if (rt.isStale(seq)) return;

        if (summary?.status === "unavailable") {
          rt.render(unavailableView(summary.reason ?? "今日结论暂不可用", {
            title: "今日结论不可用",
            gaps: summary.gaps,
          }));
          return;
        }

        const body = h("div", { class: "cp-summary" },
          renderTodaySummary(summary ?? {}),
          panelGaps(summary?.gaps));
        rt.render(body);
      } catch (error) {
        if (rt.disposed) return;
        rt.error(error, load, "今日结论加载失败");
      }
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});
