/** 涨跌家数条：比例用色块，计数用文字，颜色不是唯一编码。 */
import { h } from "../core/dom.js";
import { summarizeBreadth } from "../charts/breadth.js";

function segment(kind, pct) {
  if (!(pct > 0)) return null;
  return h("i", { class: `breadth__seg breadth__seg--${kind}`, style: `width:${pct.toFixed(1)}%` });
}

export function renderBreadth(rows, { scope = "观察池" } = {}) {
  const summary = summarizeBreadth(rows);
  if (!summary.total) {
    return h("p", { class: "breadth breadth--empty muted", text: "涨跌家数不可用：当前没有可统计的标的。" });
  }
  const legend = `涨 ${summary.up} · 跌 ${summary.down} · 平 ${summary.flat}`
    + (summary.unknown ? ` · 缺失 ${summary.unknown}（不计入比例）` : "");
  return h("div", { class: "breadth", role: "group", "aria-label": `${scope}涨跌家数 ${legend}` },
    h("div", { class: "breadth__track", "aria-hidden": "true" },
      segment("up", summary.upPct),
      segment("flat", summary.flatPct),
      segment("down", summary.downPct),
    ),
    h("p", { class: "breadth__legend", text: `${scope} · ${legend}` }),
  );
}
