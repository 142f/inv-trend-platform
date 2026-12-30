/** 页面：行情总览。L1 指数卡片（结论）→ L2 全市场行情表（依据）→ L3 行下钻到详情。 */
import { MARKET_ORDER, MARKETS, QUOTE_LIMIT } from "../core/constants.js";
import { api } from "../core/http.js";
import { currencyOf, formatAmplitudePct, formatDate, formatPercent, formatPrice, formatSigned, formatVolume, marketLabel, priceDigits, trendArrow, trendClass } from "../core/format.js";
import { fragment, h } from "../core/dom.js";
import { readPref, writePref } from "../core/prefs.js";
import { replaceQuery } from "../core/router.js";
import { renderBreadth } from "../components/breadth-bar.js";
import { renderDataStrip } from "../components/data-strip.js";
import { renderTodaySummary } from "../components/decision-card.js";
import { renderSparkline } from "../components/sparkline.js";
import { renderEmptyState, renderErrorBox, renderSkeletonCards, renderSkeletonTable } from "../components/states.js";
import { COLUMNS, filterRows, renderQuoteTable } from "../components/quote-table.js";

function formatTurnover(value, market) {
  const formatted = formatVolume(value);
  if (formatted === "—") return formatted;
  const currency = currencyOf(market);
  return currency && currency !== "—" ? `${currency} ${formatted}` : formatted;
}

function resolveSnapshotLabel(meta, asOf) {
  if (asOf) return `指数快照 · ${formatDate(asOf)}`;
  const dates = Object.values(meta?.markets ?? {})
    .map((item) => item?.as_of)
    .filter(Boolean)
    .sort();
  if (dates.length) return `指数快照 · ${formatDate(dates[dates.length - 1])}`;
  return "指数快照 · 离线快照";
}

function indexCard(index) {
  // 指数是点位不是价格：个别市场源给 3 位小数（港股），指数统一按 2 位展示
  const digits = Math.min(priceDigits(index), 2);
  const cls = trendClass(index.change_pct);
  const klineHref = `#/kline/${index.market}/${encodeURIComponent(index.symbol)}`;
  const sparkHost = h("span", { class: "spark spark--empty", role: "img", "aria-label": "近 5 日走势加载中", text: "走势加载中…" });
  const turnover = formatTurnover(index.turnover, index.market);
  const card = h("article", { class: `quote-card quote-card--${cls}` },
    h("div", { class: "quote-card__name" },
      h("span", { text: index.name ?? index.symbol }),
      h("span", { class: "badge", title: `${marketLabel(index.market)} · 源 ${index.source ?? "未知"}`, text: marketLabel(index.market) }),
    ),
    h("a", { class: `quote-card__price num ${cls}`, href: klineHref, title: `查看 ${index.name ?? index.symbol} K 线`, text: formatPrice(index.close, digits) }),
    h("div", { class: `quote-card__delta num ${cls}`, text: `${trendArrow(index.change_pct)} ${formatPercent(index.change_pct)} · ${formatSigned(index.change, digits)}` }),
    h("dl", { class: "quote-card__meta" },
      h("div", {}, h("dt", { text: "振幅" }), h("dd", { class: "num", text: formatAmplitudePct(index.high, index.low, index.prev_close) })),
      h("div", {}, h("dt", { text: "成交额" }),
        // 源未提供时给出原因，而不是整屏破折号
        h("dd", { class: "num" + (turnover === "—" ? " muted" : ""), title: turnover === "—" ? "该市场数据源未提供指数成交额" : `计价币种 ${currencyOf(index.market)}`,
          text: turnover === "—" ? "源未提供" : turnover })),
    ),
    sparkHost,
  );
  return { card, sparkHost };
}

export async function renderOverview(mount, { meta, navigate, query = {}, announce, registerCleanup, watchlist = [] }) {
  const page = h("div", { class: "page page--overview" });
  mount.replaceChildren(page);
  const summaryHost = h("div", { id: "today-summary" },
    h("section", { class: "card" },
      h("div", { class: "card__title" }, h("h2", { text: "今日结论（3 分钟看完）" })),
      h("p", { class: "muted", text: "正在计算市场状态与持仓结论…" }),
    ));
  page.append(renderDataStrip(meta), summaryHost);
  // 离开总览时中止所有在途请求，避免孤儿请求回写到已卸载的页面
  const controller = new AbortController();
  let disposed = false;
  let loadSeq = 0;
  registerCleanup?.(() => {
    disposed = true;
    loadSeq += 1;
    controller.abort();
    table?.destroy?.();
    table = null;
  });

  const snapshotLabel = h("span", { class: "muted", text: resolveSnapshotLabel(meta) });
  const cards = h("div", { class: "grid grid--cards", id: "index-cards" });
  const ratioNote = h("p", { class: "muted", id: "chinext-dividend-ratio", text: "创业板红利比加载中…" });
  const breadthHost = h("div", { id: "breadth" });
  const filters = h("div", { class: "seg", role: "group", "aria-label": "市场筛选" });
  const count = h("span", { class: "muted" });
  const tableHost = h("div");
  page.append(
    h("section", { class: "card", "aria-labelledby": "overview-index-title" },
      h("div", { class: "card__title" }, h("h1", { id: "overview-index-title", text: "行情总览" }), snapshotLabel),
      ratioNote,
      cards,
    ),
    h("section", { class: "card", "aria-labelledby": "overview-table-title" },
      h("div", { class: "card__title" }, h("h2", { id: "overview-table-title", text: "全市场行情" }), filters),
      breadthHost,
      h("div", { class: "toolbar" }, count),
      tableHost,
    ),
  );

  // 视图状态优先级：链接 query > 本地偏好 > 默认值；变更时同时写回两处。
  const marketPref = readPref("overview", "market", "ALL");
  const sortPref = readPref("overview", "sort", { key: "change_pct", direction: "desc" });
  const validSort = (key) => COLUMNS.some((col) => col.key === key);
  let market = ["ALL", ...MARKET_ORDER].includes(query.market) ? query.market : (["ALL", ...MARKET_ORDER].includes(marketPref) ? marketPref : "ALL");
  const tableState = {
    key: validSort(query.sort) ? query.sort : (validSort(sortPref?.key) ? sortPref.key : "change_pct"),
    direction: ["asc", "desc"].includes(query.dir) ? query.dir : (["asc", "desc"].includes(sortPref?.direction) ? sortPref.direction : "desc"),
  };
  const syncView = () => {
    writePref("overview", "market", market);
    writePref("overview", "sort", { ...tableState });
    replaceQuery({ market: market === "ALL" ? undefined : market, sort: tableState.key, dir: tableState.direction });
  };

  let rows = [];
  let table = null;
  const paintTable = () => {
    const visible = filterRows(rows, { market });
    count.textContent = `共 ${visible.length} 条 · 点击行查看详情`;
    breadthHost.replaceChildren(renderBreadth(visible, { scope: market === "ALL" ? "全部市场" : marketLabel(market) }));
    if (!visible.length) {
      table = null;
      tableHost.replaceChildren(renderEmptyState("该市场暂无标的", "切换市场筛选，或稍后重试。"));
      return;
    }
    // 表格实例只创建一次：筛选/排序只换数据，不重建 DOM
    if (!table) {
      table = renderQuoteTable(visible, {
        sort: tableState,
        deferPaint: true,
        onSortChange: (next) => { tableState.key = next.key; tableState.direction = next.direction; syncView(); },
        onSelect: (row) => navigate(`#/stock/${row.market}/${encodeURIComponent(row.symbol)}`),
      });
      tableHost.replaceChildren(table);
      table.repaint();
    } else {
      table.setRows(visible);
    }
  };
  for (const [key, label] of [["ALL", "全部"], ...MARKET_ORDER.map((k) => [k, MARKETS[k].label])]) {
    filters.append(h("button", {
      type: "button", text: label, "data-market": key, "aria-pressed": market === key ? "true" : "false",
      onclick: (event) => {
        market = key;
        for (const button of filters.children) button.setAttribute("aria-pressed", button === event.currentTarget ? "true" : "false");
        syncView();
        paintTable();
      },
    }));
  }

  // 今日结论与行情表解耦：摘要失败不影响行情表，反之亦然
  const loadSummary = async () => {
    const symbols = (watchlist ?? []).slice(0, 8).map((item) => `${item.market}:${item.symbol}`);
    try {
      const summary = await api.decisionSummary(symbols, { signal: controller.signal });
      if (disposed) return;
      summaryHost.replaceChildren(renderTodaySummary(summary));
    } catch (error) {
      if (disposed) return;
      summaryHost.replaceChildren(h("section", { class: "card" },
        h("div", { class: "card__title" }, h("h2", { text: "今日结论（3 分钟看完）" })),
        renderErrorBox(error.message, { title: "决策摘要加载失败（不给默认看多结论）", onRetry: loadSummary }),
      ));
    }
  };

  async function load() {
    const seq = ++loadSeq;
    table?.destroy?.();
    table = null;
    cards.replaceChildren(fragment(...renderSkeletonCards(6, 96)));
    tableHost.replaceChildren(renderSkeletonTable());
    breadthHost.replaceChildren();
    count.textContent = "加载中…";
    try {
      const payload = await api.quotes({ limit: QUOTE_LIMIT }, { signal: controller.signal });
      if (disposed || seq !== loadSeq) return;
      rows = payload.rows ?? [];
      snapshotLabel.textContent = resolveSnapshotLabel(meta, payload.as_of);
      const indices = payload.indices ?? [];

      // 先渲染指数卡片与行情表，避免被 K 线 Sparkline 请求阻塞首屏
      const cardEntries = indices.map((index) => indexCard(index));
      if (cardEntries.length) {
        cards.replaceChildren(fragment(...cardEntries.map((entry) => entry.card)));
      } else {
        cards.replaceChildren(renderEmptyState("指数数据不可用", "本次快照未包含指数行情。"));
      }
      paintTable();
      announce?.(`行情已更新，共 ${rows.length} 条`);
      api.chinextDividendRatio({ signal: controller.signal })
        .then((reading) => {
          if (disposed || seq !== loadSeq) return;
          ratioNote.textContent = reading?.ratio === null || reading?.ratio === undefined
            ? "创业板 / 红利参考：当前快照未收录 SZ399006 与 SH000922 日线，比值暂不计算。"
            : reading?.advice || "创业板红利比不可用";
          ratioNote.title = reading?.advice ?? "";
        })
        .catch(() => {
          if (disposed || seq !== loadSeq) return;
          ratioNote.textContent = "创业板红利比不可用（参考接口请求失败）";
        });

      // 异步渐进回填 Sparkline（单张失败不影响其他卡片与行情表）
      indices.forEach((index, position) => {
        const { sparkHost } = cardEntries[position];
        api.kline(index.market, index.symbol, { limit: 5 }, { signal: controller.signal })
          .then((kline) => {
            if (disposed || seq !== loadSeq) return;
            const closes = (kline.bars ?? []).map((bar) => bar.close);
            sparkHost.replaceWith(renderSparkline(closes, { width: 96, height: 24, label: `${index.name ?? index.symbol} 近 5 日走势` }));
          })
          .catch((error) => {
            if (disposed || seq !== loadSeq) return;
            // 卡片内保持短文，原始错误放 title，避免技术文案挤占版面
            sparkHost.textContent = "走势不可用";
            sparkHost.setAttribute("title", error.message);
            sparkHost.setAttribute("aria-label", `近 5 日走势不可用：${error.message}`);
          });
      });
    } catch (error) {
      if (disposed || seq !== loadSeq) return;
      // 合并为单个页面级错误态，避免 3 个区块重复弹出相同重试按钮
      cards.replaceChildren(renderErrorBox(error.message, { title: "行情数据加载失败", onRetry: load }));
      breadthHost.replaceChildren();
      tableHost.replaceChildren();
      count.textContent = "加载失败";
      announce?.(`行情加载失败：${error.message}`);
    }
  }
  await load();
  void loadSummary();
}
