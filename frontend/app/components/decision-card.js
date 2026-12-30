/** 决策卡：把后端的规则化结论渲染成「一句话 + 依据 + 触发/失效条件 + 数据时间」。 */
import { NULL_TEXT } from "../core/constants.js";
import { h } from "../core/dom.js";

const STANCE_CLASS = { bullish: "up", bearish: "down", neutral: null, unknown: null };

/** 单标的决策卡（详情页顶部）。 */
export function renderDecisionCard(card) {
  const stance = card?.stance ?? "unknown";
  const cls = STANCE_CLASS[stance] ?? null;
  const section = h("section", { class: "card decision", "aria-labelledby": "decision-title" });
  section.append(
    h("div", { class: "card__title" },
      h("h2", { id: "decision-title", text: "决策卡：现在该做什么" }),
      h("span", { class: `chip ${cls ? `chip--${cls}` : ""}`.trim(), text: card?.stance_label ?? "无结论" }),
    ),
    h("p", { class: `decision__headline ${cls ?? ""}`.trim(), text: card?.headline ?? "无结论" }),
  );

  const evidence = card?.evidence ?? [];
  if (evidence.length) {
    section.append(h("ul", { class: "decision__ev" }, ...evidence.map((item) => h("li", {},
      h("span", { class: "decision__ev-label", text: item.label ?? "" }),
      h("span", { class: "num", text: item.value ?? NULL_TEXT }),
      h("span", { class: "muted", text: item.conclusion ?? "" }),
    ))));
  } else {
    section.append(h("p", { class: "muted", text: "无依据可展示：该标的指标样本不足或加载失败。" }));
  }

  if (card?.trigger || card?.invalidation) {
    section.append(h("div", { class: "decision__cond" },
      h("div", {}, h("span", { class: "muted", text: "触发条件 " }), h("span", { text: card.trigger ?? NULL_TEXT })),
      h("div", {}, h("span", { class: "muted", text: "失效条件 " }), h("span", { text: card.invalidation ?? NULL_TEXT })),
    ));
  }
  if (card?.valuation_note) {
    section.append(h("p", { class: "muted", text: `估值参考：${card.valuation_note}` }));
  }
  if (card?.gaps?.length) {
    section.append(h("ul", { class: "gap-list" }, ...card.gaps.map((gap) => h("li", { text: gap }))));
  }
  const time = card?.data_time ?? {};
  section.append(h("p", { class: "muted decision__meta",
    text: `动作：${card?.action ?? "无结论"} · 置信度 ${card?.confidence ?? "low"} · 交易日 ${time.as_of ?? NULL_TEXT} · 最后一根 K 线 ${time.last_bar ?? NULL_TEXT} · ${time.bar_count ?? 0} 根` }));
  return section;
}

function positionLine(item) {
  return h("li", {},
    h("a", { href: `#/stock/${item.market}/${encodeURIComponent(item.symbol)}`, text: `${item.symbol}` }),
    h("span", { class: "muted", text: ` ${item.qty ?? NULL_TEXT} 股 @ ${item.avg_price ?? NULL_TEXT}` }),
    item.unrealized_pnl === null || item.unrealized_pnl === undefined
      ? null
      : h("span", { class: `num ${Number(item.unrealized_pnl) >= 0 ? "up" : "down"}`, text: ` 浮盈亏 ${Number(item.unrealized_pnl).toFixed(2)}` }),
  );
}

/**
 * 首页「今日结论」：市场状态 + 持仓 + 自选，三段各一句话。
 * 任何一段缺数据都必须写明原因，不能渲染成「无事发生」。
 */
export function renderTodaySummary(summary) {
  const section = h("section", { class: "card decision decision--summary", "aria-labelledby": "today-title" });
  const state = summary?.market_state ?? {};
  section.append(
    h("div", { class: "card__title" },
      h("h2", { id: "today-title", text: "今日结论（3 分钟看完）" }),
      h("span", { class: "chip", text: `快照 ${summary?.as_of ?? NULL_TEXT}` }),
    ),
    h("p", { class: `decision__headline ${STANCE_CLASS[state.stance] ?? ""}`.trim(), text: state.headline ?? "无结论：市场状态不可用" }),
  );

  const ev = state.evidence ?? [];
  if (ev.length) {
    section.append(h("ul", { class: "decision__ev" }, ...ev.map((item) => h("li", {},
      h("span", { class: "decision__ev-label", text: item.label ?? "" }),
      h("span", { class: "num", text: item.value ?? NULL_TEXT }),
      h("span", { class: "muted", text: item.conclusion ?? "" }),
    ))));
  }

  const positions = summary?.positions ?? { status: "unavailable", reason: "持仓状态未知" };
  const watch = summary?.watchlist ?? [];
  const posBody = positions.status === "ok"
    ? h("ul", { class: "decision__list" }, ...positions.positions.map(positionLine))
    : h("p", { class: "muted", text: positions.status === "empty" ? (positions.reason ?? "当前没有持仓") : `持仓不可用：${positions.reason ?? "未知原因"}` });
  const watchBody = watch.length
    ? h("ul", { class: "decision__list" }, ...watch.map((item) => h("li", {},
      h("a", { href: `#/stock/${item.market}/${encodeURIComponent(item.symbol)}`, text: `${item.symbol}` }),
      h("span", { class: "muted", text: ` ${item.stance_label ?? "无结论"} · ${item.headline ?? ""}` }),
    )))
    : h("p", { class: "muted", text: "自选为空：加自选后这里给出盯盘结论。" });

  section.append(h("div", { class: "grid grid--split decision__cols" },
    h("div", {}, h("div", { class: "group-head" }, h("h3", { text: "持仓" })), posBody),
    h("div", {}, h("div", { class: "group-head" }, h("h3", { text: "自选 / 指定标的" })), watchBody),
  ));

  const gaps = [...(state.gaps ?? [])];
  if (gaps.length) {
    section.append(h("ul", { class: "gap-list" }, ...gaps.map((gap) => h("li", { text: gap }))));
  }
  section.append(h("p", { class: "muted decision__meta", text: summary?.disclaimer ?? "规则化结论，仅研究用途，不构成投资建议" }));
  return section;
}