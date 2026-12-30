/**
 * 行情组面板：指数卡片、涨跌家数、行情表、自选股、搜索。
 * 取数：cockpitBootstrap / quotes / search；自选来自 ctx.getState().watchlist。
 */
import { registerPanel } from "../../kernel/registry.js";
import { h } from "../../../core/dom.js";
import {
  formatAmplitudePct, formatPercent, formatPrice, formatVolume,
  marketLabel, priceDigits, trendArrow, trendClass,
} from "../../../core/format.js";
import { renderBreadth } from "../../../components/breadth-bar.js";
import { summarizeBreadth } from "../../../charts/breadth.js";
import { renderQuoteTable } from "../../../components/quote-table.js";
import { renderSearchBox } from "../../../components/search-box.js";
import { panelEmpty, panelError, panelGaps, miniTable } from "../shared.js";
import { makeRuntime, normalizeEntry, entryKey, unavailableView, volumeText } from "./util.js";

function bootstrapQuery(ctx, extra = {}) {
  const symbol = ctx?.symbol ?? {};
  return {
    market: symbol.market ?? "ALL",
    symbol: symbol.symbol ?? null,
    quote_limit: 60,
    ...extra,
  };
}

async function loadBootstrap(ctx, signal) {
  return ctx.api.cockpitBootstrap(bootstrapQuery(ctx), { signal });
}

function indexCard(index, ctx) {
  // 指数是点位不是价格：统一 2 位小数（与总览页口径一致）。
  const digits = Math.min(priceDigits(index), 2);
  const cls = trendClass(index.change_pct);
  const turnoverMissing = index.turnover === null || index.turnover === undefined;
  const turnoverText = turnoverMissing
    ? "源未提供"
    : volumeText(index.turnover, index.market);
  const card = h("button", {
    type: "button",
    class: `cp-index-card cp-index-card--${cls}`,
    title: `点击切换到 ${index.name ?? index.symbol}`,
    onclick: () => {
      ctx?.setSymbol?.({ market: index.market, symbol: index.symbol, name: index.name ?? index.symbol });
      ctx?.announce?.(`已切换到 ${index.name ?? index.symbol}`);
    },
  },
    h("div", { class: "cp-index-card__name" },
      h("span", { class: "cp-index-card__title", text: index.name ?? index.symbol }),
      h("span", { class: "cp-index-card__market", text: marketLabel(index.market) })),
    h("div", { class: `cp-index-card__price num ${cls}`, text: formatPrice(index.close, digits) }),
    h("div", { class: `cp-index-card__delta num ${cls}`,
      text: `${trendArrow(index.change_pct)} ${formatPercent(index.change_pct)}` }),
    h("div", { class: "cp-index-card__meta" },
      h("span", { text: `振幅 ${formatAmplitudePct(index.high, index.low, index.prev_close)}` }),
      h("span", {
        class: turnoverMissing ? "cp-index-card__turnover cp-index-card__turnover--na" : "cp-index-card__turnover",
        title: turnoverMissing ? "该市场数据源未提供指数成交额" : `计价币种 ${index.market ?? ""}`,
        text: turnoverMissing ? "成交额 源未提供" : `成交额 ${turnoverText}`,
      })),
  );
  return card;
}

/* ---------------- market.indices ---------------- */

registerPanel({
  id: "market.indices",
  title: "指数卡片",
  group: "行情",
  kind: "native",
  size: { w: 12, h: 3 },
  dataDeps: ["/cockpit/bootstrap", "/quotes"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在加载指数…");
      let data = null;
      try {
        data = await loadBootstrap(ctx, rt.signal);
      } catch {
        data = null;
      }
      if (rt.isStale(seq)) return;

      let indices = data?.indices ?? data?.quotes?.indices ?? [];
      if (!indices.length) {
        // bootstrap 失败/无指数时回退到行情接口的指数段（limit=1 仅取快照元信息）。
        try {
          const fallback = await ctx.api.quotes({ limit: 1 }, { signal: rt.signal });
          if (rt.isStale(seq)) return;
          indices = fallback?.indices ?? [];
        } catch (error) {
          if (!rt.disposed) rt.error(error, load, "指数加载失败");
          return;
        }
      }
      if (rt.isStale(seq)) return;

      if (!indices.length) {
        rt.render(unavailableView(
          "指数行情不可用：本次快照未包含指数数据，或指数接口请求失败。",
          { title: "指数不可用", gaps: data?.gaps ?? null },
        ));
        return;
      }
      rt.render(h("div", { class: "cp-index-grid" }, ...indices.map((item) => indexCard(item, ctx))));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- market.breadth ---------------- */

registerPanel({
  id: "market.breadth",
  title: "涨跌家数",
  group: "行情",
  kind: "native",
  size: { w: 6, h: 3 },
  dataDeps: ["/cockpit/bootstrap"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在统计涨跌家数…");
      try {
        const data = await loadBootstrap(ctx, rt.signal);
        if (rt.isStale(seq)) return;
        if (data?.status === "unavailable") {
          rt.render(unavailableView(data.reason ?? "涨跌家数暂不可用", { gaps: data.gaps }));
          return;
        }
        const rows = data?.quotes?.rows ?? data?.rows ?? [];
        const summary = summarizeBreadth(rows);
        rt.render(h("div", { class: "cp-breadth" },
          renderBreadth(rows, { scope: `观察池 ${rows.length} 只` }),
          h("p", { class: "cp-breadth__note",
            text: `统计口径：观察池 ${rows.length} 只（涨 ${summary.up} / 跌 ${summary.down} / 平 ${summary.flat}${summary.unknown ? ` / 缺失 ${summary.unknown}` : ""}），缺失不计入比例。` }),
          panelGaps(data?.gaps)));
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "涨跌家数加载失败");
      }
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- market.quotes ---------------- */

registerPanel({
  id: "market.quotes",
  title: "行情表",
  group: "行情",
  kind: "native",
  size: { w: 8, h: 4 },
  dataDeps: ["/quotes"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);
    let table = null;
    rt.addCleanup(() => { table?.destroy?.(); table = null; });

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在加载行情…");
      let payload;
      try {
        payload = await ctx.api.quotes({ limit: 200 }, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "行情表加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (payload?.status === "unavailable") {
        rt.render(unavailableView(payload.reason ?? "行情暂不可用", { gaps: payload.gaps }));
        return;
      }
      const rows = payload.rows ?? [];
      if (!rows.length) {
        rt.empty("暂无行情", "当前快照没有可展示的行情行，可稍后重试或检查快照生成。");
        return;
      }

      table?.destroy?.();
      table = renderQuoteTable(rows, {
        onSelect: (row) => {
          ctx?.setSymbol?.({ market: row.market, symbol: row.symbol, name: row.name ?? null });
          ctx?.announce?.(`已选择 ${row.name ?? row.symbol}`);
        },
      });
      container.__panel.table = table;

      const truncated = payload.truncated === true
        || (payload.total !== null && payload.total !== undefined && rows.length < Number(payload.total));
      rt.render(h("div", { class: "cp-quotes" },
        truncated ? h("p", { class: "cp-truncated",
          text: `结果已截断：仅返回前 ${rows.length} 条（服务端共 ${payload.total ?? "未知"} 条），全量可在行情总览查看。` }) : null,
        table));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- market.watchlist ---------------- */

registerPanel({
  id: "market.watchlist",
  title: "自选股",
  group: "行情",
  kind: "native",
  size: { w: 4, h: 4 },
  dataDeps: ["/quotes"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      const state = ctx?.getState?.() ?? {};
      const entries = (Array.isArray(state.watchlist) ? state.watchlist : [])
        .map(normalizeEntry).filter(Boolean);

      if (!entries.length) {
        rt.empty("暂无自选股", "去行情表点击任意一行，把标的加入自选；也可在个股详情页点击「加自选」。");
        return;
      }

      rt.loading("正在加载自选行情…");
      let payload;
      try {
        payload = await ctx.api.quotes({
          symbols: entries.map(entryKey).join(","),
          limit: 200,
        }, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "自选行情加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (payload?.status === "unavailable") {
        rt.render(unavailableView(payload.reason ?? "自选行情暂不可用", { gaps: payload.gaps }));
        return;
      }

      const rowsByKey = new Map((payload.rows ?? []).map((row) => [`${row.market}:${row.symbol}`, row]));
      const columns = [
        {
          key: "name", label: "名称", align: "left",
          render: (entry) => h("div", { class: "cp-watch-name" },
            h("span", { text: entry.name ?? entry.symbol }),
            h("span", { class: "cp-sub", text: `${entry.symbol} · ${marketLabel(entry.market)}` })),
        },
        {
          key: "close", label: "最新价", align: "right",
          render: (entry) => {
            const row = rowsByKey.get(entryKey(entry));
            return row ? h("span", { class: `num ${trendClass(row.change_pct)}`,
              text: formatPrice(row.close, priceDigits(row)) }) : "—";
          },
        },
        {
          key: "change_pct", label: "涨跌幅", align: "right",
          render: (entry) => {
            const row = rowsByKey.get(entryKey(entry));
            if (!row) return "—";
            return h("span", { class: `num ${trendClass(row.change_pct)}`,
              text: `${trendArrow(row.change_pct)} ${formatPercent(row.change_pct)}` });
          },
        },
        { key: "group", label: "分组", align: "left", render: (entry) => entry.group ?? "默认分组" },
        {
          key: "status", label: "行情", align: "left",
          render: (entry) => rowsByKey.has(entryKey(entry))
            ? h("span", { class: "cp-watch-ok", text: "正常" })
            : h("span", { class: "cp-watch-missing", text: "行情不可用" }),
        },
      ];

      rt.render(h("div", { class: "cp-watchlist" },
        miniTable(entries, columns, {
          onRowClick: (entry) => {
            ctx?.setSymbol?.({ market: entry.market, symbol: entry.symbol, name: entry.name ?? null });
            ctx?.announce?.(`已选择 ${entry.name ?? entry.symbol}`);
          },
          emptyText: "暂无自选",
          maxRows: 100,
        }),
        panelGaps(payload.gaps)));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- market.search ---------------- */

registerPanel({
  id: "market.search",
  title: "搜索",
  group: "行情",
  kind: "native",
  size: { w: 4, h: 3 },
  dataDeps: ["/search"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);
    const feedback = h("div", { class: "cp-search-feedback" });
    const hint = h("p", { class: "cp-search-hint",
      text: "输入代码或名称开始搜索，如 AAPL / 600519 / 00700；结果按回车或点击行切换标的。" });
    // 测试 DOM 垫片没有 style 对象，用 style 属性切换显隐（浏览器同样生效）。
    const showHint = () => hint.removeAttribute("style");
    const hideHint = () => hint.setAttribute("style", "display:none");

    // 直接复用搜索框的防抖、键盘导航与高亮；查询失败由本面板收敛为错误态。
    const runQuery = async (q) => {
      const keyword = String(q ?? "").trim();
      if (!keyword) {
        feedback.replaceChildren();
        showHint();
        return [];
      }
      hideHint();
      try {
        const payload = await ctx.api.search(keyword, 20, { signal: rt.signal });
        if (rt.disposed) return [];
        if (payload?.status === "unavailable") {
          feedback.replaceChildren(unavailableView(payload.reason ?? "搜索服务暂不可用", { gaps: payload.gaps }));
          return [];
        }
        const rows = payload.rows ?? [];
        feedback.replaceChildren(rows.length
          ? h("p", { class: "cp-search-count", text: `共 ${rows.length} 条匹配 · 点击行切换标的` })
          : h("p", { class: "cp-search-empty", text: `没有找到与「${keyword}」匹配的代码或名称。` }));
        return rows;
      } catch (error) {
        if (rt.disposed) return [];
        feedback.replaceChildren(panelError(error, {
          onRetry: () => runQuery(keyword),
          title: "搜索失败",
        }));
        return [];
      }
    };

    const box = renderSearchBox({
      onQuery: runQuery,
      onSelect: (row) => {
        ctx?.setSymbol?.({ market: row.market, symbol: row.symbol, name: row.name ?? null });
        ctx?.announce?.(`已选择 ${row.name ?? row.symbol}`);
      },
    });
    box.input.addEventListener("input", () => {
      if (!box.input.value.trim()) {
        showHint();
        feedback.replaceChildren();
      }
    });

    rt.render(h("div", { class: "cp-search" }, box.root, hint, feedback));
    const refresh = async () => {
      const keyword = box.input.value.trim();
      if (!keyword) {
        box.setResults([]);
        showHint();
        feedback.replaceChildren();
        return;
      }
      const rows = await runQuery(keyword);
      box.setResults(rows);
    };
    container.__panel.query = runQuery;
    container.__panel.setResults = (rows) => box.setResults(rows);
    container.__panel.refresh = refresh;
    return rt.cleanup;
  },
});
