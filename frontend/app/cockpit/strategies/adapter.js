/**
 * 策略面板契约校验 + 通用适配器。
 *
 * 职责：
 * 1. validateStrategyMeta / validateStrategyResult：策略元数据与求值结果的唯一校验入口；
 * 2. createStrategyPanel：把「元数据驱动的参数控件 + 四态渲染 + 标的联动 + 卸载清理」
 *    收敛成一个可直接交给 registerPanel 的面板 spec；
 * 3. remoteEvaluator：服务端策略的统一求值函数（走 ctx.api，禁止面板直接 fetch）。
 *
 * 设计约束（与 contract.js 一致）：
 * - 缺数据必须是 unavailable/insufficient_data + reason，禁止用 0/空数组冒充有效值；
 * - 无当前标的且面板要求标的时，只显示引导空态，不发起任何请求（含注册表请求）；
 * - 卸载后不得再写 DOM：disposed 标记 + AbortController + 清理定时器/订阅。
 */
import { STRATEGY_STATUS } from "../contract.js";
import { h } from "../../core/dom.js";
import {
  panelLoading,
  panelError,
  panelEmpty,
  statusPill,
} from "../panels/shared.js";
import { renderStrategyResult } from "./render.js";

const META_REQUIRED_STRINGS = ["id", "name", "version", "timeframe"];
const PARAM_TYPES = ["text", "number", "select"];

/** 后端注册表用 int/float/str/enum 这类语言中立写法，前端控件只认 text/number/select。 */
const PARAM_TYPE_ALIASES = Object.freeze({
  int: "number",
  integer: "number",
  float: "number",
  double: "number",
  decimal: "number",
  str: "text",
  string: "text",
  enum: "select",
  choice: "select",
});

/** 归一化参数类型：未知写法原样返回，交给校验去报错（不静默猜）。 */
export function normalizeParamType(type) {
  if (typeof type !== "string") return type;
  const key = type.trim().toLowerCase();
  if (PARAM_TYPES.includes(key)) return key;
  return PARAM_TYPE_ALIASES[key] ?? type;
}

/** 注册表缓存：键是 ctx.api（WeakMap），同一页面只拉一次 /api/strategies。 */
const META_CACHE = new WeakMap();

/** 元数据里 data_deps / requires_symbol 在契约注释里是 camelCase，后端注册表是 snake_case，两者都认。 */
function pickDeps(meta) {
  return meta?.data_deps ?? meta?.dataDeps ?? null;
}
function pickRequiresSymbol(meta) {
  return meta?.requires_symbol ?? meta?.requiresSymbol ?? null;
}

/**
 * 校验策略元数据。
 * @param {object} meta
 * @returns {string[]} 问题清单；空数组表示通过
 */
export function validateStrategyMeta(meta) {
  const problems = [];
  if (!meta || typeof meta !== "object" || Array.isArray(meta)) {
    return ["策略元数据必须是对象"];
  }
  for (const key of META_REQUIRED_STRINGS) {
    if (typeof meta[key] !== "string" || !meta[key].trim()) {
      problems.push(`缺少 ${key}`);
    }
  }
  if (!Array.isArray(meta.params)) {
    problems.push("params 必须是数组");
  } else {
    meta.params.forEach((param, index) => {
      const where = `params[${index}]`;
      if (!param || typeof param !== "object") {
        problems.push(`${where} 必须是对象`);
        return;
      }
      if (typeof param.key !== "string" || !param.key.trim()) {
        problems.push(`${where}.key 缺失`);
      }
      if (typeof param.label !== "string" || !param.label.trim()) {
        problems.push(`${where}.label 缺失`);
      }
      if (!PARAM_TYPES.includes(normalizeParamType(param.type))) {
        problems.push(`${where}.type 必须是 text/number/select（实际：${String(param.type)}）`);
      }
      if (!Object.prototype.hasOwnProperty.call(param, "default")) {
        problems.push(`${where}.default 缺失`);
      }
    });
  }
  if (!Array.isArray(pickDeps(meta))) {
    problems.push("缺少 data_deps（字符串数组）");
  }
  if (typeof pickRequiresSymbol(meta) !== "boolean") {
    problems.push("缺少 requires_symbol（布尔）");
  }
  return problems;
}

const BLANK_VALUES = new Set(["", "—", "–", "-", "null", "undefined"]);

function isBlankMetricValue(value) {
  if (value === null || value === undefined) return true;
  if (typeof value === "number") return !Number.isFinite(value);
  return BLANK_VALUES.has(String(value).trim());
}

/**
 * 校验策略求值结果。
 * @param {object} result
 * @returns {string[]} 问题清单；空数组表示通过
 */
export function validateStrategyResult(result) {
  const problems = [];
  if (!result || typeof result !== "object" || Array.isArray(result)) {
    return ["策略结果必须是对象"];
  }
  if (!STRATEGY_STATUS.includes(result.status)) {
    problems.push(`status 必须是 ${STRATEGY_STATUS.join("/")} 之一（实际：${String(result.status)}）`);
  }
  if (result.status === "ok") {
    if (typeof result.headline !== "string" || !result.headline.trim()) {
      problems.push("ok 结果必须给出 headline（一句话结论）");
    }
    if (!Array.isArray(result.metrics)) {
      problems.push("ok 结果的 metrics 必须是数组");
    } else if (result.metrics.length === 0) {
      problems.push("ok 结果的 metrics 为空：禁止返回没有任何计算值的空壳结果");
    } else if (result.metrics.every((metric) => isBlankMetricValue(metric?.value))) {
      problems.push("ok 结果的所有 metric.value 都是空/—：禁止用空值冒充计算结果");
    }
    if (
      result.direction !== -1
      && result.direction !== 0
      && result.direction !== 1
      && result.direction !== null
    ) {
      problems.push("direction 必须是 -1/0/1/null");
    }
  } else if (result.status) {
    // unavailable / error / insufficient_data（以及非法 status）都必须带原因。
    if (typeof result.reason !== "string" || !result.reason.trim()) {
      problems.push(`${result.status} 结果必须给出 reason（原因原文）`);
    }
  }
  return problems;
}

const STATUS_PILL = Object.freeze({
  loading: { text: "计算中", tone: "flat" },
  ok: { text: "已计算", tone: "ok" },
  insufficient_data: { text: "数据不足", tone: "warn" },
  unavailable: { text: "不可用", tone: "warn" },
  error: { text: "失败", tone: "down" },
});

/**
 * 把策略面板的公共行为组装成 registerPanel 可接受的 spec。
 *
 * @param {object} options
 * @param {string} options.id            面板 id（如 strategy.trend_decision），发布后不可改
 * @param {string} [options.strategyId]  策略注册表 id；静态 meta 存在时可由 meta.id 推断
 * @param {object} [options.meta]        静态元数据；不传则 mount 时从 /api/strategies 懒加载
 * @param {(ctx:object, params:object)=>Promise<object>} options.evaluate
 * @param {Function} [options.render]    结果渲染器，默认 renderStrategyResult
 * @param {{w:number,h:number}} [options.size]
 * @param {{w:number,h:number}} [options.minSize]
 * @param {string} [options.group]        面板分组，默认「策略」
 * @param {string[]} [options.dataDeps]  显式数据依赖（懒加载 meta 时也能在注册期声明）
 * @param {boolean} [options.requiresSymbol]
 * @param {number} [options.symbolPollMs] 无显式订阅钩子时的标的轮询间隔（ms），默认 1000；0 关闭
 */
export function createStrategyPanel(options = {}) {
  const {
    id,
    title = null,
    strategyId,
    meta: staticMeta = null,
    evaluate,
    render = renderStrategyResult,
    size = null,
    minSize = null,
    group = "策略",
    dataDeps = null,
    requiresSymbol = null,
    symbolPollMs = 1000,
  } = options;

  if (!id || typeof id !== "string") {
    throw new Error("createStrategyPanel 缺少面板 id");
  }
  if (typeof evaluate !== "function") {
    throw new Error(`策略面板 ${id} 缺少 evaluate 求值函数`);
  }
  const sid = strategyId ?? staticMeta?.id;
  if (!sid) {
    throw new Error(`策略面板 ${id} 缺少 strategyId（或静态 meta.id）`);
  }
  const resolvedRequiresSymbol = requiresSymbol
    ?? (staticMeta ? pickRequiresSymbol(staticMeta) !== false : true);

  const spec = {
    id,
    ...(title ? { title } : {}),
    kind: "strategy",
    strategyId: sid,
    group,
    ...(size ? { size } : {}),
    ...(minSize ? { minSize } : {}),
    dataDeps: dataDeps ?? pickDeps(staticMeta) ?? [],
    requiresSymbol: resolvedRequiresSymbol,
    mount(container, ctx) {
      return mountStrategy(container, ctx, {
        id,
        strategyId: sid,
        staticMeta,
        evaluate,
        render,
        requiresSymbol: resolvedRequiresSymbol,
        symbolPollMs,
      });
    },
  };
  return spec;
}

function mountStrategy(container, ctx, opts) {
  let disposed = false;
  let runSeq = 0;
  let meta = opts.staticMeta;
  let currentAbort = null;
  let pollTimer = null;
  let unsubscribeSymbol = null;
  let shellBuilt = false;
  const params = {};

  const root = h("div", { class: "cp-strategy" });
  const headHost = h("div", { class: "cp-strategy-head" });
  const paramsHost = h("div", { class: "cp-strategy-params" });
  const bodyHost = h("div", { class: "cp-strategy-body" });
  root.append(headHost, paramsHost, bodyHost);
  container.replaceChildren(root);

  const symbolKey = () => `${ctx?.symbol?.market ?? ""}:${ctx?.symbol?.symbol ?? ""}`;
  const hasSymbol = () => Boolean(ctx?.symbol?.market && ctx?.symbol?.symbol);

  function setPill(status) {
    const config = STATUS_PILL[status] ?? { text: "待求值", tone: "flat" };
    headHost.replaceChildren(
      h("div", { class: "cp-strategy-head__title" },
        h("span", { class: "cp-strategy-head__name", text: meta?.name ?? opts.strategyId }),
        h("span", { class: "cp-strategy-head__id", text: `${meta?.id ?? opts.strategyId}@${meta?.version ?? "?"}` })),
      statusPill(config.text, config.tone),
    );
  }

  function buildParamControls() {
    const schema = Array.isArray(meta?.params) ? meta.params : [];
    for (const param of schema) {
      if (!(param.key in params)) params[param.key] = param.default;
    }
    const controls = schema.map((param) => {
      const label = h("label", { class: "cp-strategy-param" },
        h("span", { class: "cp-strategy-param__label", text: String(param.label ?? param.key) }),
        buildControl(param));
      return label;
    });
    paramsHost.replaceChildren(...controls);
  }

  function buildControl(param) {
    const kind = normalizeParamType(param.type);
    const common = {
      class: "cp-strategy-param__control",
      "data-key": param.key,
      "aria-label": String(param.label ?? param.key),
    };
    const onCommit = (event) => {
      if (disposed) return;
      const raw = event?.target?.value;
      if (kind === "number") {
        if (raw === "" || raw === null || raw === undefined) {
          params[param.key] = null;
        } else {
          const num = Number(raw);
          params[param.key] = Number.isFinite(num) ? num : raw;
        }
      } else {
        params[param.key] = raw;
      }
      void run();
    };

    if (kind === "select") {
      const options = Array.isArray(param.options) ? param.options : [];
      return h("select", {
        ...common,
        onchange: onCommit,
      }, ...options.map((option) => {
        const value = typeof option === "object" ? option.value : option;
        const text = typeof option === "object" ? (option.label ?? option.value) : option;
        return h("option", { value: String(value), text: String(text), ...(String(params[param.key]) === String(value) ? { selected: "selected" } : {}) });
      }));
    }
    return h("input", {
      ...common,
      type: kind === "number" ? "number" : "text",
      value: params[param.key] === null || params[param.key] === undefined ? "" : String(params[param.key]),
      ...(param.min !== undefined ? { min: String(param.min) } : {}),
      ...(param.max !== undefined ? { max: String(param.max) } : {}),
      ...(param.step !== undefined ? { step: String(param.step) } : kind === "number" ? { step: "any" } : {}),
      onchange: onCommit,
    });
  }

  async function loadMetaIfNeeded() {
    if (meta) return true;
    bodyHost.replaceChildren(panelLoading("正在读取策略注册表…"));
    try {
      // 5 个面板共用同一份注册表：按 api 实例缓存「进行中的 Promise」，避免每个面板各打一次
      // /api/strategies。缓存要在**发请求的同一 tick** 写入，否则同屏面板并发挂载时都会各发一次。
      // 用 WeakMap（键是 api 对象）而不是模块级变量，测试里换 api 桩不会互相污染。
      let pending = ctx.api ? META_CACHE.get(ctx.api) : null;
      if (!pending && ctx.api) {
        pending = Promise.resolve(ctx.api.strategies());
        META_CACHE.set(ctx.api, pending);
        // 失败不要留下坏缓存，否则「重试」永远拿到同一个 rejected promise
        pending.catch(() => { if (META_CACHE.get(ctx.api) === pending) META_CACHE.delete(ctx.api); });
      }
      const payload = await (pending ?? ctx.api.strategies());
      if (disposed) return false;
      const rows = Array.isArray(payload)
        ? payload
        : (payload?.rows ?? payload?.strategies ?? []);
      const found = rows.find((row) => row?.id === opts.strategyId);
      if (!found) {
        bodyHost.replaceChildren(panelError(
          new Error(`注册表里没有该策略：${opts.strategyId}（请确认后端策略注册表已加载，或改用客户端适配器）`),
          { onRetry: retry },
        ));
        setPill("error");
        return false;
      }
      meta = found;
      return true;
    } catch (error) {
      if (disposed) return false;
      bodyHost.replaceChildren(panelError(error, { onRetry: retry }));
      setPill("error");
      return false;
    }
  }

  async function run() {
    if (disposed) return;
    const seq = ++runSeq;
    currentAbort?.abort?.();
    currentAbort = new AbortController();
    bodyHost.replaceChildren(panelLoading());
    setPill("loading");
    try {
      const evalCtx = { ...ctx, signal: currentAbort.signal };
      const result = await opts.evaluate(evalCtx, { ...params });
      if (disposed || seq !== runSeq) return;
      bodyHost.replaceChildren(opts.render(result));
      setPill(result?.status ?? "ok");
    } catch (error) {
      if (disposed || seq !== runSeq) return;
      // 主动取消（切换标的/参数导致的旧请求）不弹错误框。
      if (error?.name === "AbortError" || currentAbort.signal.aborted) return;
      bodyHost.replaceChildren(panelError(error, { onRetry: retry }));
      setPill("error");
    }
  }

  function retry() {
    if (disposed) return;
    // 真实内核的 refresh 会整体重挂该面板（重新拉 meta + 求值）；
    // 测试/无内核环境下降级为就地重跑。
    if (typeof ctx?.refresh === "function") {
      ctx.refresh();
    } else {
      void ensureAndRun();
    }
  }

  async function ensureAndRun() {
    if (disposed) return;
    // 无标的且该面板要求标的：只给引导，不发任何请求（含注册表请求）。
    if (opts.requiresSymbol && !hasSymbol()) {
      headHost.replaceChildren();
      paramsHost.replaceChildren();
      bodyHost.replaceChildren(panelEmpty(
        "需要先选一只标的",
        "在行情表/自选里点一行，或搜索一只",
      ));
      return;
    }
    const ready = await loadMetaIfNeeded();
    if (!ready || disposed) return;
    if (!shellBuilt) {
      buildParamControls();
      shellBuilt = true;
    }
    await run();
  }

  // 标的联动：优先使用内核显式订阅钩子；没有时用轮询兜底（真实 cockpit 走 remount，
  // 此分支只服务于「同一 ctx 对象原地改 symbol」的测试/未来内核）。
  let lastKey = symbolKey();
  const onSymbolChange = () => {
    if (disposed) return;
    const next = symbolKey();
    if (next === lastKey) return;
    lastKey = next;
    void ensureAndRun();
  };
  if (typeof ctx?.onSymbolChange === "function") {
    unsubscribeSymbol = ctx.onSymbolChange(onSymbolChange);
  } else if (typeof ctx?.subscribeSymbol === "function") {
    unsubscribeSymbol = ctx.subscribeSymbol(onSymbolChange);
  } else if (typeof ctx?.subscribe === "function") {
    unsubscribeSymbol = ctx.subscribe((state) => {
      const key = `${state?.market ?? ""}:${state?.symbol ?? ""}`;
      if (key !== lastKey) {
        lastKey = key;
        onSymbolChange();
      }
    });
  } else if (opts.symbolPollMs > 0 && typeof setInterval === "function") {
    pollTimer = setInterval(() => {
      if (disposed) return;
      if (symbolKey() !== lastKey) {
        lastKey = symbolKey();
        void ensureAndRun();
      }
    }, opts.symbolPollMs);
    pollTimer.unref?.();
  }

  function cleanup() {
    if (disposed) return;
    disposed = true;
    currentAbort?.abort?.();
    if (pollTimer) clearInterval(pollTimer);
    if (typeof unsubscribeSymbol === "function") {
      try { unsubscribeSymbol(); } catch { /* 订阅清理失败不影响卸载 */ }
    }
  }

  ctx?.registerCleanup?.(cleanup);
  void ensureAndRun();
  return cleanup;
}

/**
 * 服务端策略求值器：统一走 ctx.api.strategyEvaluate，禁止面板直接 fetch。
 *
 * @param {string} strategyId
 * @returns {(ctx:object, params:object)=>Promise<object>}
 */
export function remoteEvaluator(strategyId) {
  return async function evaluate(ctx, params = {}) {
    const symbol = ctx?.symbol ?? {};
    const query = { market: symbol.market, symbol: symbol.symbol, ...params };

    // 组合回放需要当前标的 + 自选前 5 个（逗号分隔）。
    if (strategyId === "portfolio_backtest") {
      const watchlist = ctx?.getState?.()?.watchlist ?? [];
      const symbols = [];
      if (symbol.market && symbol.symbol) {
        symbols.push(`${symbol.market}:${symbol.symbol}`);
      }
      for (const item of watchlist.slice(0, 5)) {
        if (!item) continue;
        if (item.market && item.symbol) symbols.push(`${item.market}:${item.symbol}`);
        else if (item.symbol) symbols.push(String(item.symbol));
      }
      query.symbols = [...new Set(symbols.filter(Boolean))].join(",");
    }

    const options = ctx?.signal ? { signal: ctx.signal } : undefined;
    return ctx.api.strategyEvaluate(strategyId, query, options);
  };
}
