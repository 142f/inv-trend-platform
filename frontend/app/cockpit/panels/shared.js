/**
 * 面板共用件：状态位、指标条、小表格。
 *
 * 为什么单独一层：19 个面板要长得一样、报错口径一样（缺数据就说缺、不补零）。
 * 面板各自画 DOM 会导致「同一个缺口三种文案」，评审时无法验收。
 */
import { h } from "../../core/dom.js";
import { formatNumber, marketLabel, trendClass } from "../../core/format.js";
import { renderEmptyState, renderErrorBox } from "../../components/states.js";

export const panelBody = (...children) => h("div", { class: "cp-body" }, ...children);

export function panelLoading(text = "加载中…") {
  return h("div", { class: "cp-state cp-state--loading", role: "status" }, h("span", { class: "cp-spinner", "aria-hidden": "true" }), h("span", { text }));
}

export function panelError(error, { onRetry = null, title = "加载失败" } = {}) {
  const message = error?.message ? String(error.message) : String(error ?? "未知错误");
  return renderErrorBox(message, { onRetry, title });
}

export function panelEmpty(title, hint) {
  return renderEmptyState(title, hint);
}

/** 统一「缺口」提示：缺数据/不可用时必须显式说明，不能留白。 */
export function panelGaps(gaps = [], { title = "数据缺口" } = {}) {
  const items = (gaps ?? []).filter(Boolean);
  if (!items.length) return null;
  return h("div", { class: "cp-gaps", role: "note" },
    h("div", { class: "cp-gaps__title", text: title }),
    h("ul", { class: "cp-gaps__list" }, ...items.map((item) => h("li", { text: String(item) }))));
}

export function statusPill(text, tone = "flat") {
  return h("span", { class: `cp-pill cp-pill--${tone}`, text: String(text) });
}

/**
 * 指标条：`[{label, value, unit, tone}]`，tone 决定红绿（与全站一致：红涨绿跌）。
 * value 里已经带了 unit（如后端 fmt_percent 返回 "-5.14%" 又给 unit:"%"）时不重复渲染单位。
 */
export function metricRow(items = [], { columns = null } = {}) {
  const list = (items ?? []).filter(Boolean);
  if (!list.length) return null;
  const shownUnit = (item) => {
    if (!item.unit) return null;
    const text = item.value === null || item.value === undefined ? "" : String(item.value);
    const unit = String(item.unit);
    return text && text.trimEnd().endsWith(unit) ? null : unit;
  };
  return h("div", { class: "cp-metrics", style: columns ? `grid-template-columns: repeat(${columns}, minmax(0, 1fr));` : null },
    ...list.map((item) => h("div", { class: "cp-metric" },
      h("div", { class: "cp-metric__label", text: String(item.label ?? "") }),
      h("div", { class: `cp-metric__value ${item.tone ? trendClass(item.tone === "flat" ? 0 : item.tone === "up" ? 1 : -1) : ""}` },
        h("span", { text: item.value === null || item.value === undefined || item.value === "" ? "—" : String(item.value) }),
        shownUnit(item) ? h("span", { class: "cp-metric__unit", text: shownUnit(item) }) : null))));
}

/** 极简表格：面板里只读展示用，列定义 `[{key,label,align,render}]`。 */
export function miniTable(rows = [], columns = [], { onRowClick = null, emptyText = "暂无数据", maxRows = 50 } = {}) {
  const list = (rows ?? []).slice(0, maxRows);
  if (!list.length) return h("div", { class: "cp-table__empty", text: emptyText });
  return h("div", { class: "cp-table-wrap" },
    h("table", { class: "cp-table" },
      h("thead", {}, h("tr", {}, ...columns.map((col) => h("th", { class: col.align ? `is-${col.align}` : null, text: col.label })))),
      h("tbody", {}, ...list.map((row, index) => h("tr", {
        class: onRowClick ? "is-clickable" : null,
        tabindex: onRowClick ? "0" : null,
        onclick: onRowClick ? () => onRowClick(row, index) : null,
        onkeydown: onRowClick ? (event) => { if (event?.key === "Enter") onRowClick(row, index); } : null,
      }, ...columns.map((col) => {
        const value = col.render ? col.render(row, index) : row?.[col.key];
        return h("td", { class: [col.align ? `is-${col.align}` : "", col.tone ? `is-${col.tone(row)}` : ""].filter(Boolean).join(" ") || null },
          value === null || value === undefined || value === "" ? "—" : (typeof value === "object" ? value : String(value)));
      }))))));
}

/** 标的展示：`美股 · AAPL 苹果`，缺名称时只显示代码（不猜名字）。 */
export function symbolLabel({ market, symbol, name } = {}) {
  const head = market ? marketLabel(market) : "";
  const tail = symbol ? String(symbol) : "—";
  return [head, tail, name ? String(name) : ""].filter(Boolean).join(" ");
}

/** 数字兜底：null/NaN 一律「—」，绝不显示 0。 */
export const num = (value, digits = 2) => (value === null || value === undefined || !Number.isFinite(Number(value)) ? "—" : formatNumber(Number(value), digits));

/** 面板级时间戳（数据时间，不写「刚刚」）。 */
export function asOfLine(asOf) {
  return h("div", { class: "cp-asof", text: `数据时间 ${asOf ? String(asOf) : "未知"}` });
}

/** 面板内小标题。 */
export function sectionTitle(text, hint = null) {
  return h("div", { class: "cp-section-title" },
    h("span", { text: String(text) }),
    hint ? h("span", { class: "cp-section-title__hint", text: String(hint) }) : null);
}