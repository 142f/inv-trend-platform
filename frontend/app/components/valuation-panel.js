/** 估值与基本面面板：字段值 + 横截面 PE 分位 + 同侪对比；缺失一律写明原因。 */
import { NULL_TEXT } from "../core/constants.js";
import { h } from "../core/dom.js";

function fieldGrid(fields) {
  return h("div", { class: "stat-grid" }, ...fields.map((field) => h("div", { class: "stat" },
    h("span", { class: "stat__label", text: field.label }),
    h("span", {
      class: `stat__value num ${field.raw === null ? "muted" : ""}`.trim(),
      title: field.text ?? "",
      text: field.value ?? NULL_TEXT,
    }),
  )));
}

function peersBlock(peers) {
  const line = (title, items) => h("div", {},
    h("div", { class: "group-head" }, h("h3", { text: title })),
    items.length
      ? h("ul", { class: "decision__list" }, ...items.map((item) => h("li", {},
        h("span", { text: `${item.symbol} ${item.name ?? ""}`.trim() }),
        h("span", { class: "num", text: ` PE ${item.pe}` }),
      )))
      : h("p", { class: "muted", text: "无可比样本" }),
  );
  return h("div", { class: "grid grid--split" },
    line("更便宜（同库 PE 更低）", peers?.cheaper ?? []),
    line("更贵（同库 PE 更高）", peers?.richer ?? []),
  );
}

export function renderValuationPanel(panel) {
  const section = h("section", { class: "card", "aria-labelledby": "valuation-title" });
  const title = h("div", { class: "card__title" },
    h("h2", { id: "valuation-title", text: "估值与基本面" }),
    h("span", { class: "chip", text: panel?.status === "ok" ? "SEC EDGAR" : "不可用" }),
  );
  section.append(title);

  if (!panel || panel.status === "unavailable") {
    section.append(
      h("p", { class: "decision__headline", text: "基本面不可用" }),
      h("ul", { class: "gap-list" }, ...(panel?.gaps ?? [panel?.reason ?? "原因未知"]).map((gap) => h("li", { text: gap }))),
      h("p", { class: "muted", text: "这是数据缺口，不是 0：页面不会用美股数据顶替，也不做估算。" }),
    );
    return section;
  }

  section.append(fieldGrid(panel.fields ?? []));

  const valuation = panel.valuation ?? {};
  const block = h("div", { class: "valuation" });
  if (valuation.status === "ok") {
    const pct = Number(valuation.pe_percentile ?? 0);
    block.append(
      h("p", {}, h("span", { class: "muted", text: "PE 横截面分位 " }),
        h("span", { class: "num", text: `${valuation.pe_percentile}%` }),
        h("span", { class: "muted", text: `（越低成本越便宜；${valuation.percentile_scope ?? ""}）` })),
      h("div", { class: "range__track", role: "meter", "aria-label": "PE 横截面分位", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)) },
        h("i", { class: "range__fill", style: `width:${Math.max(0, Math.min(100, pct)).toFixed(1)}%` }),
      ),
      h("p", { class: "muted", text: `中位 PE ${valuation.median_pe} 倍 · 相对中位数 ${valuation.premium_to_median_pct ?? NULL_TEXT}% · 样本 ${valuation.sample} 只` }),
    );
  } else {
    block.append(h("p", { class: "muted", text: `估值分位不可用：${valuation.reason ?? "原因未知"}` }));
  }
  section.append(block);
  section.append(peersBlock(panel.peers));

  const time = panel.data_time ?? {};
  section.append(h("p", { class: "muted decision__meta",
    text: `财报期 ${time.fiscal_end ?? NULL_TEXT} · 申报 ${time.form ?? NULL_TEXT} ${time.filed ?? NULL_TEXT} · 快照 ${time.as_of ?? NULL_TEXT} · 口径：${panel.scope_note ?? ""}` }));
  if (panel.source_url) {
    section.append(h("p", { class: "muted", text: `原始记录：${panel.source_url}（本地只读，不发起外部请求）` }));
  }
  if (panel.gaps?.length) {
    section.append(h("ul", { class: "gap-list" }, ...panel.gaps.map((gap) => h("li", { text: gap }))));
  }
  return section;
}