/**
 * 策略结果渲染器：把 StrategyResult 画成统一的「结论 + 指标 + 仓位 + 证据 + 曲线 + 缺口」。
 *
 * 硬规则：
 * - 先跑 validateStrategyResult；契约不符时渲染「契约不符：…」而不是抛异常/显示半成品；
 * - status !== "ok" 时只显示原因（含后端命令/原文），不渲染任何指标、仓位、曲线数字；
 * - 缺失字段显式「—」并注明「未给出」，绝不补 0。
 */
import { h } from "../../core/dom.js";
import { formatNumber, formatPrice } from "../../core/format.js";
import { renderSparkline } from "../../components/sparkline.js";
import {
  panelBody,
  panelGaps,
  sectionTitle,
  asOfLine,
  metricRow,
} from "../panels/shared.js";
import { validateStrategyResult } from "./adapter.js";

const NON_OK_TITLE = Object.freeze({
  insufficient_data: "数据不足",
  unavailable: "当前不可用",
  error: "计算失败",
});

function formatWeight(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  // 约定：|w| <= 1 视为小数权重（0.6 = 60%）；大于 1 视为已经是百分数。
  const percent = Math.abs(num) <= 1 ? num * 100 : num;
  return `${percent.toFixed(2)}%`;
}

function formatQty(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  return Number.isInteger(num) ? String(num) : formatNumber(num, 0);
}

/** 契约不符兜底：把问题清单直接展示给用户，而不是让面板白屏。 */
export function renderContractViolation(problems) {
  const list = Array.isArray(problems) && problems.length
    ? problems
    : ["结果结构不符合策略契约"];
  return h("div", { class: "cp-strategy-contract", role: "alert" },
    h("div", { class: "cp-strategy-contract__title", text: "契约不符" }),
    h("ul", { class: "cp-strategy-contract__list" },
      ...list.map((item) => h("li", { text: String(item) }))));
}

/**
 * 非 ok 状态：只给原因原文与文本型数据缺口，不渲染指标/仓位/曲线等任何计算数值。
 * （reason 原文中保留的命令、根数等数字属于「原因原文」，按要求原样展示。）
 */
function renderNonOk(result) {
  const status = result?.status ?? "error";
  const title = NON_OK_TITLE[status] ?? "未完成";
  const reason = typeof result?.reason === "string" && result.reason.trim()
    ? result.reason
    : "未给出具体原因";
  const children = [
    h("div", { class: `cp-strategy-reason cp-strategy-reason--${status}`, role: "status" },
      h("div", { class: "cp-strategy-reason__title", text: title }),
      h("div", { class: "cp-strategy-reason__text", text: reason })),
  ];
  const gaps = panelGaps(result?.gaps);
  if (gaps) children.push(gaps);
  return panelBody(...children);
}

function renderConclusion(result) {
  const dir = result.direction;
  const arrow = dir === 1 ? "▲" : dir === -1 ? "▼" : "–";
  const cls = dir === 1 ? "up" : dir === -1 ? "down" : "flat";
  return h("div", { class: `cp-strategy-conclusion cp-strategy-conclusion--${cls}` },
    h("span", { class: "cp-strategy-conclusion__arrow", "aria-hidden": "true", text: arrow }),
    h("span", { class: "cp-strategy-conclusion__headline", text: String(result.headline) }));
}

function renderPositionHint(hint) {
  if (!hint || typeof hint !== "object") return null;
  const fields = [
    { key: "weight", label: "目标权重", format: formatWeight },
    { key: "stop", label: "止损价", format: (v) => formatPrice(v, 2) },
    { key: "qty", label: "建议股数", format: formatQty },
    { key: "basis", label: "依据", format: (v) => String(v), isText: true },
  ];
  const items = fields.map((field) => {
    const raw = hint[field.key];
    const missing = raw === null || raw === undefined || (typeof raw === "string" && !raw.trim());
    const valueNode = missing
      ? h("span", { class: "cp-strategy-na" },
        h("span", { text: "—" }),
        h("span", { class: "cp-strategy-na__note", text: "未给出" }))
      : h("span", {
        class: field.isText ? "cp-strategy-position__basis" : "cp-strategy-position__value",
        text: field.format(raw),
      });
    return h("div", { class: "cp-strategy-position__item" },
      h("span", { class: "cp-strategy-position__label", text: field.label }),
      valueNode);
  });
  return h("div", { class: "cp-strategy-position" },
    sectionTitle("仓位提示"),
    h("div", { class: "cp-strategy-position__grid" }, ...items));
}

function renderEvidence(evidence) {
  const items = (Array.isArray(evidence) ? evidence : [])
    .map((item) => (item === null || item === undefined ? "" : String(item).trim()))
    .filter(Boolean);
  if (!items.length) return null;
  const shown = items.slice(0, 8);
  const rest = items.slice(8);
  const block = [
    h("ul", { class: "cp-strategy-evidence" },
      ...shown.map((text) => h("li", { text }))),
  ];
  if (rest.length) {
    block.push(h("details", { class: "cp-strategy-evidence__more" },
      h("summary", { text: `还有 ${rest.length} 条证据` }),
      h("ul", { class: "cp-strategy-evidence" },
        ...rest.map((text) => h("li", { text })))));
  }
  return h("div", { class: "cp-strategy-evidence-block" },
    sectionTitle("证据与口径"),
    ...block);
}

function renderSeries(series) {
  if (!Array.isArray(series) || !series.length) return null;
  const items = series.map((entry, index) => {
    const points = Array.isArray(entry?.points) ? entry.points : [];
    const values = points
      .map((point) => Number(point?.y))
      .filter((value) => Number.isFinite(value));
    if (!values.length) return null;
    const label = typeof entry?.label === "string" && entry.label.trim()
      ? entry.label
      : `序列 ${index + 1}`;
    return h("div", { class: "cp-strategy-series__item" },
      h("div", { class: "cp-strategy-series__label", text: label }),
      renderSparkline(values, {
        width: 240,
        height: 64,
        label,
        direction: entry?.direction ?? null,
      }));
  }).filter(Boolean);
  if (!items.length) return null;
  return h("div", { class: "cp-strategy-series" }, ...items);
}

function renderCompute(compute) {
  if (!compute || typeof compute !== "object") return null;
  const parts = [];
  if (compute.engine) parts.push(`引擎 ${String(compute.engine)}`);
  if (compute.cost_model) parts.push(`成本模型 ${String(compute.cost_model)}`);
  const elapsed = Number(compute.elapsed_ms);
  if (Number.isFinite(elapsed)) parts.push(`耗时 ${elapsed.toFixed(0)} ms`);
  if (!parts.length) return null;
  return h("div", { class: "cp-strategy-compute", text: parts.join(" · ") });
}

/**
 * 渲染策略结果。任何契约问题都收敛为「契约不符」提示，不抛出。
 * @param {object} result StrategyResult
 * @returns {HTMLElement}
 */
export function renderStrategyResult(result) {
  const problems = validateStrategyResult(result);
  if (problems.length) {
    return renderContractViolation(problems);
  }
  if (result.status !== "ok") {
    return renderNonOk(result);
  }

  const children = [
    renderConclusion(result),
    result.as_of ? asOfLine(result.as_of) : null,
    metricRow(result.metrics),
    renderPositionHint(result.position_hint),
    renderEvidence(result.evidence),
    renderSeries(result.series),
    panelGaps(result.gaps),
    renderCompute(result.compute),
  ].filter(Boolean);

  return panelBody(...children);
}
