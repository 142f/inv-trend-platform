/**
 * 个股组面板：详情、K 线、指标通过率、决策卡、估值基本面。
 * 全部需要当前标的（requiresSymbol）；无标的时给空态与「在行情表选一只」指引。
 */
import { registerPanel } from "../../kernel/registry.js";
import { h } from "../../../core/dom.js";
import { INDICATORS, KLINE_LIMIT, PERIODS } from "../../../core/constants.js";
import {
  formatDateTime, formatPercent, formatPrice, formatSigned,
  marketLabel, priceDigits, trendArrow, trendClass,
} from "../../../core/format.js";
import { renderDecisionCard } from "../../../components/decision-card.js";
import { renderValuationPanel } from "../../../components/valuation-panel.js";
import {
  groupPassRate, renderIndicatorSection, renderPassRate,
} from "../../../components/indicator-groups.js";
import { renderScoreBar } from "../../../components/score-bar.js";
import { mountKlineChart } from "../../../components/kline-chart.js";
import { panelError, panelGaps, metricRow, statusPill } from "../shared.js";
import { makeRuntime, unavailableView } from "./util.js";

function requireSymbol(ctx, rt) {
  const symbol = ctx?.symbol;
  if (!symbol?.market || !symbol?.symbol) {
    rt.empty("未选择标的", "在行情表中点击任意一行，选择一只标的后查看详情。");
    return null;
  }
  return {
    market: String(symbol.market).toUpperCase(),
    symbol: String(symbol.symbol),
    name: symbol.name ?? null,
  };
}

function warmupNote(text = "预热未完成：指标样本不足，通过率与评分均不作为结论。") {
  return h("div", { class: "cp-warn", role: "note", text });
}

function syncSeg(seg, activeKeys) {
  for (const button of seg.children) {
    button.setAttribute("aria-pressed", activeKeys.includes(button.getAttribute("data-key")) ? "true" : "false");
  }
}

/* ---------------- symbol.detail ---------------- */

registerPanel({
  id: "symbol.detail",
  title: "个股详情",
  group: "个股",
  kind: "native",
  size: { w: 8, h: 5 },
  requiresSymbol: true,
  dataDeps: ["/quotes/{market}/{symbol}", "/indicators/{market}/{symbol}"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const symbol = requireSymbol(ctx, rt);
      if (!symbol) return;
      const seq = rt.nextSeq();
      rt.loading("正在加载个股详情…");

      const [quoteResult, indicatorResult] = await Promise.allSettled([
        ctx.api.quote(symbol.market, symbol.symbol, { signal: rt.signal }),
        ctx.api.indicators(symbol.market, symbol.symbol, { signal: rt.signal }),
      ]);
      if (rt.isStale(seq)) return;

      if (quoteResult.status === "rejected") {
        rt.error(quoteResult.reason, load, `标的 ${symbol.symbol} 详情加载失败`);
        return;
      }

      const payload = quoteResult.value ?? {};
      if (payload.status === "unavailable" || payload.quote?.status === "unavailable") {
        rt.render(unavailableView(payload.reason ?? payload.quote?.reason ?? "标的行情不可用", {
          gaps: payload.gaps ?? payload.quote?.gaps,
        }));
        return;
      }

      const quote = payload.quote ?? {};
      const digits = priceDigits(quote);
      const cls = trendClass(quote.change_pct);
      const head = h("div", { class: "cp-quote-head" },
        h("div", { class: "cp-quote-head__title" },
          h("strong", { text: quote.name ?? symbol.name ?? symbol.symbol }),
          h("span", { class: "cp-chip", text: marketLabel(symbol.market) })),
        h("div", { class: `cp-quote-head__price num ${cls}`, text: formatPrice(quote.close, digits) }),
        h("div", { class: `cp-quote-head__delta num ${cls}`,
          text: `${trendArrow(quote.change_pct)} ${formatSigned(quote.change, digits)} · ${formatPercent(quote.change_pct)}` }),
        h("div", { class: "cp-quote-head__meta",
          text: `${symbol.symbol} · 来源 ${payload.source ?? quote.source ?? "未知"} · 数据时间 ${quote.as_of ?? "未知"}` }),
      );

      const children = [
        head,
        metricRow((payload.stats ?? []).map((item) => ({
          label: item.label,
          value: item.value,
          tone: item.cls ?? null,
        }))),
      ];

      if (indicatorResult.status === "fulfilled") {
        const indicators = indicatorResult.value ?? {};
        if (indicators.warmup_ok === false) children.push(warmupNote());
        children.push(renderIndicatorSection(indicators));
      } else {
        children.push(panelError(indicatorResult.reason, {
          onRetry: load,
          title: "指标加载失败（报价与关键指标仍可查看）",
        }));
      }

      const gaps = panelGaps(payload.data_gaps ?? payload.gaps);
      if (gaps) children.push(gaps);
      rt.render(h("div", { class: "cp-detail" }, ...children));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- symbol.kline ---------------- */

registerPanel({
  id: "symbol.kline",
  title: "K 线",
  group: "个股",
  kind: "native",
  size: { w: 6, h: 5 },
  requiresSymbol: true,
  dataDeps: ["/kline/{market}/{symbol}"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);
    const state = { period: "6M", indicators: ["MA"] };
    let chart = null;
    let activeController = null;
    let cache = null;
    let cachePeriod = null;

    const periodSeg = h("div", { class: "cp-seg", role: "group", "aria-label": "周期切换" },
      ...PERIODS.map((period) => h("button", {
        type: "button", class: "cp-seg__btn", "data-key": period.key,
        "aria-pressed": state.period === period.key ? "true" : "false",
        text: period.label,
        onclick: () => {
          state.period = period.key;
          syncSeg(periodSeg, [state.period]);
          void load({ force: true });
        },
      })));
    const indicatorSeg = h("div", { class: "cp-seg", role: "group", "aria-label": "指标开关" },
      ...INDICATORS.map((indicator) => h("button", {
        type: "button", class: "cp-seg__btn", "data-key": indicator.key,
        "aria-pressed": state.indicators.includes(indicator.key) ? "true" : "false",
        text: indicator.label,
        onclick: () => {
          const has = state.indicators.includes(indicator.key);
          state.indicators = has
            ? state.indicators.filter((key) => key !== indicator.key)
            : [...state.indicators, indicator.key];
          syncSeg(indicatorSeg, state.indicators);
          void load({ force: false });
        },
      })));

    const summary = h("div", { class: "cp-kline-summary", text: "加载中…" });
    const host = h("div", { class: "cp-kline-host" });
    rt.render(h("div", { class: "cp-kline" },
      h("div", { class: "cp-kline-toolbar" }, periodSeg, indicatorSeg),
      summary,
      host));

    rt.addCleanup(() => {
      activeController?.abort();
      chart?.destroy?.();
      chart = null;
    });

    const daysOf = (period) => PERIODS.find((item) => item.key === period)?.days ?? null;

    const load = async ({ force = false } = {}) => {
      const symbol = requireSymbol(ctx, rt);
      if (!symbol) return;
      const seq = rt.nextSeq();
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      summary.textContent = "加载中…";

      let payload;
      if (!force && cache && cachePeriod === state.period) {
        payload = cache;
      } else {
        try {
          const days = daysOf(state.period);
          payload = await ctx.api.kline(symbol.market, symbol.symbol,
            { limit: days ?? KLINE_LIMIT }, { signal: controller.signal });
        } catch (error) {
          if (rt.disposed || rt.isStale(seq)) return;
          summary.textContent = `K 线加载失败：${error.message}`;
          host.replaceChildren(panelError(error, { onRetry: () => load({ force: true }), title: "K 线加载失败" }));
          return;
        }
        if (rt.isStale(seq)) return;
        cache = payload;
        cachePeriod = state.period;
      }

      if (payload?.status === "unavailable") {
        rt.render(unavailableView(payload.reason ?? "K 线数据不可用", { gaps: payload.gaps }));
        return;
      }

      const bars = payload.bars ?? [];
      summary.textContent = `${payload.adjust ?? "复权口径未知"} · ${bars.length} 根 · 最新 ${bars.at(-1)?.date ?? "—"} · 源 ${payload.source ?? "未知"}`;

      chart?.destroy?.();
      chart = null;
      host.replaceChildren();
      if (!bars.length) {
        host.replaceChildren(h("div", { class: "cp-kline-fallback",
          text: "该标的暂无 K 线数据（数据源未覆盖或已停牌/退市）。" }));
        return;
      }

      chart = await mountKlineChart(host, {
        bars,
        indicators: state.indicators,
        days: daysOf(state.period),
      });
      if (rt.disposed) {
        chart?.destroy?.();
        chart = null;
        return;
      }
      // mountKlineChart 内部已在挂载失败时渲染「图表不可用：<原因>」；
      // 数字摘要（根数/最新日期/复权口径）保留在 summary，不白屏。
    };

    void load({ force: true });
    container.__panel.refresh = () => load({ force: true });
    container.__panel.period = () => state.period;
    return rt.cleanup;
  },
});

/* ---------------- symbol.indicators ---------------- */

registerPanel({
  id: "symbol.indicators",
  title: "指标通过率",
  group: "个股",
  kind: "native",
  size: { w: 4, h: 4 },
  requiresSymbol: true,
  dataDeps: ["/indicators/{market}/{symbol}"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const symbol = requireSymbol(ctx, rt);
      if (!symbol) return;
      const seq = rt.nextSeq();
      rt.loading("正在计算指标通过率…");
      let data;
      try {
        data = await ctx.api.indicators(symbol.market, symbol.symbol, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "指标加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (data?.status === "unavailable") {
        rt.render(unavailableView(data.reason ?? "指标数据不可用", { gaps: data.gaps }));
        return;
      }

      const warm = data.warmup_ok !== false;
      const children = [
        h("div", { class: "cp-ind-score" },
          h("div", { class: "cp-ind-score__num",
            text: data.trend_score === null || data.trend_score === undefined ? "—" : `${data.trend_score} / 100` }),
          renderScoreBar(data.trend_score, { label: "趋势评分" })),
      ];
      if (!warm) children.push(warmupNote("预热未完成，不给结论：样本不足，以下通过率与评分不构成判断。"));

      for (const group of data.groups ?? []) {
        const rate = groupPassRate(group.items);
        children.push(h("div", { class: "cp-ind-group" },
          h("div", { class: "cp-ind-group__head" },
            h("span", { class: "cp-ind-group__title", text: group.title }),
            warm ? renderPassRate(rate) : statusPill("预热未完成", "warn")),
          metricRow((group.items ?? []).map((item) => ({
            label: item.label,
            value: item.value,
            tone: item.cls ?? null,
          })))));
      }

      if (data.missing?.length) {
        children.push(h("div", { class: "cp-ind-missing" },
          h("span", { class: "cp-sub", text: "样本不足未计算：" }),
          ...data.missing.map((name) => h("span", { class: "cp-chip cp-chip--warn", text: String(name) }))));
      }
      const gaps = panelGaps(data.gaps);
      if (gaps) children.push(gaps);
      rt.render(h("div", { class: "cp-indicators" }, ...children));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- symbol.decision ---------------- */

registerPanel({
  id: "symbol.decision",
  title: "决策卡",
  group: "个股",
  kind: "native",
  size: { w: 6, h: 4 },
  requiresSymbol: true,
  dataDeps: ["/decision/{market}/{symbol}"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const symbol = requireSymbol(ctx, rt);
      if (!symbol) return;
      const seq = rt.nextSeq();
      rt.loading("正在生成决策结论…");
      let card;
      try {
        card = await ctx.api.decision(symbol.market, symbol.symbol, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "决策结论加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (card?.status === "unavailable") {
        rt.render(unavailableView(card.reason ?? "决策数据不可用", { gaps: card.gaps }));
        return;
      }

      const children = [];
      if (card?.status === "insufficient_data") {
        children.push(h("div", { class: "cp-warn", role: "note",
          text: `数据不足，暂不给结论：${card.reason ?? card.headline ?? "样本量未达计算要求。"}` }));
      }
      children.push(renderDecisionCard(card ?? {}));
      rt.render(h("div", { class: "cp-decision" }, ...children));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- symbol.fundamentals ---------------- */

registerPanel({
  id: "symbol.fundamentals",
  title: "估值与基本面",
  group: "个股",
  kind: "native",
  size: { w: 6, h: 4 },
  requiresSymbol: true,
  dataDeps: ["/fundamentals/{market}/{symbol}"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const symbol = requireSymbol(ctx, rt);
      if (!symbol) return;
      const seq = rt.nextSeq();
      rt.loading("正在加载估值与基本面…");
      let panel;
      try {
        panel = await ctx.api.fundamentals(symbol.market, symbol.symbol, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "基本面加载失败");
        return;
      }
      if (rt.isStale(seq)) return;
      // renderValuationPanel 内部已区分 ok/unavailable：缺口显示原因与「不是 0」。
      rt.render(h("div", { class: "cp-fundamentals" }, renderValuationPanel(panel ?? {})));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});
