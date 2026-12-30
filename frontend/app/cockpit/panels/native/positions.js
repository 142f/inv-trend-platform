/**
 * 持仓组面板：持仓台账、组合与风险。
 * 台账三态严格区分 ok / empty / unavailable；unavailable 给可执行的快照命令。
 */
import { registerPanel } from "../../kernel/registry.js";
import { h } from "../../../core/dom.js";
import { formatNumber, trendClass } from "../../../core/format.js";
import { metricRow, miniTable, num, panelGaps, sectionTitle, symbolLabel } from "../shared.js";
import { makeRuntime, money, signedMoneyText, unavailableView, fractionPct } from "./util.js";

const SNAPSHOT_COMMAND = "inv-trend positions snapshot --write";

function signedMoney(value, market) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const cls = trendClass(value);
  return h("span", { class: `num ${cls}`, text: `${Number(value) >= 0 ? "+" : ""}${money(value, market)}` });
}

/* ---------------- positions.ledger ---------------- */

registerPanel({
  id: "positions.ledger",
  title: "持仓台账",
  group: "持仓",
  kind: "native",
  size: { w: 7, h: 4 },
  dataDeps: ["/positions"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在读取持仓快照…");
      let payload;
      try {
        payload = await ctx.api.positions({ signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "持仓加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      const status = payload?.status ?? "ok";
      if (status === "unavailable") {
        rt.render(unavailableView(payload.reason ?? "持仓快照不可用", {
          command: SNAPSHOT_COMMAND,
          title: "持仓不可用",
          gaps: payload.gaps,
        }));
        return;
      }
      if (status === "empty") {
        rt.empty("当前无未平仓持仓", payload.reason ?? "持仓快照已加载，没有未平仓头寸。");
        return;
      }

      const positions = Array.isArray(payload.positions) ? payload.positions : [];
      if (!positions.length) {
        rt.empty("当前无未平仓持仓", payload.reason ?? "持仓快照中没有未平仓头寸。");
        return;
      }

      // 占比按「最新市值 / 总市值」计算；最新价缺失时该行市值与占比均为 —，不补 0。
      const notionals = positions.map((item) => {
        const qty = Number(item.qty);
        const last = Number(item.last_price);
        return Number.isFinite(qty) && Number.isFinite(last) && last > 0 ? Math.abs(qty) * last : null;
      });
      const totalNotional = notionals.reduce((sum, value) => sum + (value ?? 0), 0);
      const totalPnl = positions.reduce((sum, item) => {
        const pnl = Number(item.unrealized_pnl);
        return sum + (Number.isFinite(pnl) ? pnl : 0);
      }, 0);
      const summary = payload.summary ?? {};

      const columns = [
        { key: "market", label: "市场", align: "left", render: (row) => row.market || "—" },
        { key: "symbol", label: "代码", align: "left",
          render: (row) => h("strong", { text: row.symbol || "—" }) },
        { key: "qty", label: "数量", align: "right", render: (row) => num(row.qty, 0) },
        { key: "avg_price", label: "成本", align: "right", render: (row) => money(row.avg_price, row.market) },
        { key: "last_price", label: "最新", align: "right", render: (row) => money(row.last_price, row.market) },
        { key: "unrealized_pnl", label: "浮盈亏", align: "right",
          render: (row) => signedMoney(row.unrealized_pnl, row.market) },
        { key: "stop", label: "止损", align: "right", render: (row) => money(row.stop, row.market) },
        {
          key: "weight", label: "占比", align: "right",
          render: (row, index) => {
            const notional = notionals[index];
            if (notional === null || !(totalNotional > 0)) return "—";
            return fractionPct(notional / totalNotional, 1);
          },
        },
      ];

      const summaryMetrics = metricRow([
        { label: "持仓只数", value: summary.count ?? positions.length },
        { label: "总市值(原币合计)", value: totalNotional > 0 ? formatNumber(totalNotional, 2) : "—" },
        { label: "浮动盈亏", value: signedMoneyText(totalPnl, null), tone: trendClass(totalPnl) },
        { label: "已实现盈亏", value: summary.realized_pnl === undefined || summary.realized_pnl === null
          ? "—" : signedMoneyText(summary.realized_pnl, null), tone: trendClass(summary.realized_pnl) },
      ]);

      rt.render(h("div", { class: "cp-ledger" },
        summaryMetrics,
        miniTable(positions, columns, {
          onRowClick: (row) => {
            if (!row.market || !row.symbol) return;
            ctx?.setSymbol?.({ market: row.market, symbol: row.symbol, name: null });
            ctx?.announce?.(`已选择持仓标的 ${row.symbol}`);
          },
          emptyText: "当前无未平仓持仓",
          maxRows: 100,
        }),
        panelGaps(payload.gaps)));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- portfolio.risk ---------------- */

/** 后端 /api/portfolio 的权重是「百分数」（74.83），面板内部按分数（0.7483）计算与展示。 */
function pctToFraction(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  return Math.abs(num) > 1 ? num / 100 : num;
}

/**
 * 把 /api/portfolio 的两种形状归一：
 * - 契约形状：{positions, concentration:{hhi, by_cluster, by_symbol_top5}, drawdown, equity}
 * - 真实返回：{totals, rows, clusters, drawdown, gaps}（权重为百分数）
 * 两种都认，`concentration`/`drawdown` 缺失时如实留空，不编造。
 */
export function normalizePortfolio(payload) {
  const data = payload?.portfolio && typeof payload.portfolio === "object" ? payload.portfolio : (payload ?? {});
  const totals = data.totals ?? {};
  const rows = Array.isArray(data.positions) ? data.positions : (Array.isArray(data.rows) ? data.rows : []);
  const positions = rows.map((row) => ({
    ...row,
    side: row.side ?? "long",
    weight: pctToFraction(row.weight),
    notional: row.notional ?? row.market_value ?? null,
  }));
  const clusters = Array.isArray(data.concentration?.by_cluster)
    ? data.concentration.by_cluster
    : (Array.isArray(data.clusters)
      ? data.clusters.map((item) => ({ cluster: item.cluster ?? item.name, weight: pctToFraction(item.weight), count: item.count }))
      : []);
  const concentration = {
    hhi: pctToFraction(data.concentration?.hhi ?? totals.hhi),
    by_cluster: clusters,
    by_symbol_top5: Array.isArray(data.concentration?.by_symbol_top5) ? data.concentration.by_symbol_top5 : [],
  };
  const drawdown = data.drawdown ?? {};
  if (drawdown.current_pct === undefined && drawdown.reason === undefined) {
    const gaps = Array.isArray(data.gaps) ? data.gaps : [];
    drawdown.reason = gaps.find((item) => String(item).includes("回撤")) ?? undefined;
  }
  return { ...data, positions, concentration, drawdown, totals };
}

registerPanel({
  id: "portfolio.risk",
  title: "组合与风险",
  group: "持仓",
  kind: "native",
  size: { w: 5, h: 4 },
  dataDeps: ["/portfolio", "/positions"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在计算组合风险…");
      let payload;
      try {
        payload = await ctx.api.portfolio({ signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "组合风险加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (payload?.status === "unavailable" || payload?.available === false) {
        rt.render(unavailableView(payload.reason ?? "组合风险数据不可用（缺少持仓快照或行情）。", {
          command: SNAPSHOT_COMMAND,
          title: "组合风险不可用",
          gaps: payload.gaps,
        }));
        return;
      }

      const data = normalizePortfolio(payload);
      const positions = Array.isArray(data.positions) ? data.positions : [];
      if (payload?.status === "empty" || (!positions.length && data.equity === undefined)) {
        rt.empty("当前无持仓组合", payload.reason ?? "运行持仓快照后这里给出集中度与回撤分析。");
        return;
      }

      const concentration = data.concentration ?? {};
      const clusters = Array.isArray(concentration.by_cluster) ? concentration.by_cluster : [];
      const topSymbols = Array.isArray(concentration.by_symbol_top5) ? concentration.by_symbol_top5 : [];
      const drawdown = data.drawdown ?? {};
      const totalPnl = positions.reduce((sum, item) => {
        const pnl = Number(item.unrealized_pnl);
        return sum + (Number.isFinite(pnl) ? pnl : 0);
      }, 0);
      const totalNotional = positions.reduce((sum, item) => sum + (Number(item.notional) || 0), 0);
      const maxWeight = pctToFraction(topSymbols[0]?.weight ?? data.totals?.largest_weight)
        ?? positions.reduce((max, item) => Math.max(max, Number(item.weight) || 0), 0);

      const metrics = metricRow([
        { label: "持仓只数", value: positions.length },
        { label: "名义市值", value: totalNotional > 0 ? formatNumber(totalNotional, 2) : "—" },
        { label: "浮动盈亏", value: signedMoneyText(totalPnl, null), tone: trendClass(totalPnl) },
        { label: "最大权重", value: fractionPct(maxWeight, 1) },
        { label: "HHI 集中度", value: concentration.hhi === null || concentration.hhi === undefined
          ? "—" : formatNumber(concentration.hhi, 4) },
      ]);

      const clusterBlock = h("div", { class: "cp-risk-clusters" },
        sectionTitle("簇集中度（按名义权重）"),
        clusters.length
          ? clusters.map((item) => h("div", { class: "cp-cluster" },
              h("div", { class: "cp-cluster__head" },
                h("span", { text: item.cluster ?? "未分类" }),
                h("span", { class: "num", text: fractionPct(item.weight, 1) })),
              h("div", { class: "cp-cluster__track" },
                h("i", {
                  class: "cp-cluster__fill",
                  style: `width:${Math.max(0, Math.min(100, Number(item.weight) * 100 || 0)).toFixed(1)}%`,
                }))))
          : h("p", { class: "cp-sub", text: "暂无簇权重数据（持仓缺少簇归类或市值）。" }));

      const drawdownBlock = drawdown.current_pct === null || drawdown.current_pct === undefined
        ? h("div", { class: "cp-drawdown cp-drawdown--na" },
            h("span", { class: "cp-section-title", text: "回撤" }),
            h("p", { class: "cp-sub",
              text: `回撤不可用：${drawdown.reason ?? "缺少净值序列或回撤计算所需的账户净值数据。"}` }))
        : h("div", { class: "cp-drawdown" },
            h("div", { class: "cp-section-title", text: "回撤" },
              drawdown.breached
                ? h("span", { class: "cp-pill cp-pill--danger", text: "已触发熔断阈值" })
                : h("span", { class: "cp-pill cp-pill--flat", text: "未触发熔断" })),
            h("div", { class: "cp-drawdown__grid" },
              h("span", { text: `当前 ${fractionPct(drawdown.current_pct, 2)}` }),
              h("span", { text: `峰值 ${formatNumber(drawdown.peak, 2)}` }),
              h("span", { text: `谷值 ${formatNumber(drawdown.trough, 2)}` }),
              h("span", { text: `阈值 ${fractionPct(drawdown.limit_pct, 1)}` })));

      const columns = [
        { key: "symbol", label: "标的", render: (row) => symbolLabel({ market: row.market, symbol: row.symbol, name: row.name }) },
        { key: "side", label: "方向", render: (row) => row.side === "short" ? "空" : "多" },
        { key: "cluster", label: "簇", render: (row) => row.cluster ?? "未分类" },
        { key: "weight", label: "权重", align: "right", render: (row) => fractionPct(row.weight, 1) },
        { key: "notional", label: "名义市值", align: "right", render: (row) => formatNumber(row.notional, 2) },
        { key: "unrealized_pnl", label: "浮盈亏", align: "right",
          render: (row) => signedMoney(row.unrealized_pnl, null) },
      ];

      const warnings = Array.isArray(data.warnings) && data.warnings.length
        ? h("div", { class: "cp-risk-warnings" },
            sectionTitle("风险提示"),
            h("ul", { class: "cp-gaps__list" }, ...data.warnings.map((item) => h("li", { text: String(item) }))))
        : null;

      rt.render(h("div", { class: "cp-risk" },
        metrics,
        clusterBlock,
        drawdownBlock,
        miniTable(positions, columns, { emptyText: "暂无持仓明细", maxRows: 50 }),
        warnings,
        panelGaps(payload.gaps ?? data.gaps)));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});
