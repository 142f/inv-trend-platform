/**
 * 原生面板共享工具：生命周期（disposed + AbortController + 清理注册）、
 * 统一的不可用/命令提示、金额与分数格式化。
 *
 * 只放面板级通用逻辑；口径类渲染一律走 panels/shared.js 与既有组件，
 * 不在本文件重复造表格/指标条。
 */
import { h } from "../../../core/dom.js";
import { currencyOf, formatNumber, formatVolume, marketLabel } from "../../../core/format.js";
import { panelBody, panelEmpty, panelGaps, panelLoading, panelError, statusPill } from "../shared.js";

/** 把 state.watchlist 的条目（字符串 "A:600519" 或对象）归一为 {market,symbol,name}。 */
export function normalizeEntry(entry) {
  if (!entry) return null;
  if (typeof entry === "string") {
    const [market, symbol] = entry.split(":");
    if (!market || !symbol) return null;
    return { market: String(market).toUpperCase(), symbol: String(symbol).toUpperCase(), name: null };
  }
  if (typeof entry === "object" && entry.market && entry.symbol) {
    return {
      market: String(entry.market).toUpperCase(),
      symbol: String(entry.symbol).toUpperCase(),
      name: entry.name ?? null,
      group: entry.group ?? null,
    };
  }
  return null;
}

export function entryKey(entry) {
  return `${entry.market}:${entry.symbol}`;
}

/**
 * 每个面板 mount 时创建一次的运行时：
 * - 卸载（registerCleanup 或返回的 cleanup）后 disposed=true，异步回写全部短路；
 * - 每次 load 递增 seq，旧请求即使晚回也不覆盖新结果；
 * - 面板自建的图表/监听器通过 addCleanup 注册，卸载时统一销毁。
 */
export function makeRuntime(container, ctx) {
  const controller = new AbortController();
  const cleanups = [];
  let disposed = false;
  let seq = 0;

  const root = panelBody();
  // 极简 DOM 垫片没有 classList，用属性追加（浏览器同样生效）。
  root.setAttribute("class", `${root.getAttribute("class") ?? "cp-body"} cp-native`);
  container.replaceChildren(root);

  const cleanup = () => {
    if (disposed) return;
    disposed = true;
    controller.abort();
    for (const fn of cleanups.splice(0)) {
      try { fn(); } catch { /* 卸载清理异常不能影响内核 */ }
    }
    if (container.__panel) container.__panel.disposed = true;
  };
  ctx?.registerCleanup?.(cleanup);

  const runtime = {
    root,
    signal: controller.signal,
    get disposed() { return disposed; },
    nextSeq() { return ++seq; },
    isStale(current) { return disposed || current !== seq; },
    addCleanup(fn) { if (typeof fn === "function") cleanups.push(fn); },
    cleanup,
    /** 整面板重绘（loading/error/empty/ok 都走这里）。 */
    render(node) {
      if (disposed) return;
      root.replaceChildren(node);
    },
    loading(text = "加载中…") { this.render(panelLoading(text)); },
    error(err, onRetry, title = "加载失败") {
      this.render(panelError(err, { onRetry, title }));
    },
    empty(title, hint) { this.render(panelEmpty(title, hint)); },
    gaps(items, title) { return panelGaps(items, title ? { title } : {}); },
  };

  container.__panel = {
    root,
    cleanup,
    disposed: false,
    refresh: null,
    table: null,
  };
  return runtime;
}

/**
 * 不可用态：必须显式给出原因；可选的可执行命令提示（后端快照缺失等场景）。
 * 不渲染任何指标/表格，避免把缺口伪装成 0 或 —。
 */
export function unavailableView(reason, { command = null, title = "数据不可用", gaps = null } = {}) {
  const children = [
    h("div", { class: "cp-unavailable__title", text: String(title) }),
    h("p", { class: "cp-unavailable__reason", text: String(reason ?? "原因未知") }),
  ];
  if (command) {
    children.push(h("p", { class: "cp-command-hint" },
      h("span", { class: "cp-command-hint__label", text: "请在终端运行：" }),
      h("code", { class: "cp-command", text: String(command) })));
  }
  const gapNode = panelGaps(gaps);
  if (gapNode) children.push(gapNode);
  return h("div", { class: "cp-unavailable", role: "status" }, ...children);
}

/** 带正负号的金额文本（供 metricRow 等只接受字符串值的场景；表格单元格可用 signedMoney 节点）。 */
export function signedMoneyText(value, market) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const sign = Number(value) >= 0 ? "+" : "";
  return `${sign}${money(value, market)}`;
}

/** 金额：null/非有限数一律 —，带市场币种；不补零。 */
export function money(value, market, digits = 2) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const currency = currencyOf(market);
  const num = formatNumber(Number(value), digits);
  return currency && currency !== "—" ? `${currency} ${num}` : num;
}

/** 成交量/成交额的紧凑格式（复用全站 formatVolume），缺失显式 —。 */
export function volumeText(value, market = null) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const text = formatVolume(value);
  const currency = currencyOf(market);
  return market && currency && currency !== "—" ? `${currency} ${text}` : text;
}

/** 后端比例字段多为小数（0.12 = 12%），统一转百分比字符串；null 为 —。 */
export function fractionPct(value, digits = 1) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${(Number(value) * 100).toFixed(digits)}%`;
}

/** 运维事件级别 → 配色 pill（CRITICAL/ERROR 红，WARN 黄，其余中性）。 */
export function levelPill(level) {
  const raw = String(level ?? "");
  const upper = raw.toUpperCase();
  const tone = /CRITICAL|FATAL|ERROR|ERR/.test(upper) ? "danger"
    : /WARN|WARNING/.test(upper) ? "warn"
      : /OK|NORMAL|INFO|SUCCESS/.test(upper) ? "up"
        : "flat";
  return statusPill(raw || "未知", tone);
}

/** 任务/健康状态 → 中文 pill。 */
export function healthPill(healthy, { unavailable = false, text = null } = {}) {
  if (unavailable) return statusPill(text ?? "不可用", "warn");
  if (healthy === true) return statusPill(text ?? "正常", "up");
  if (healthy === false) return statusPill(text ?? "异常", "danger");
  return statusPill(text ?? "未知", "flat");
}

/** 市场标签（null 安全）。 */
export function marketText(market) {
  return market ? marketLabel(market) : "—";
}
