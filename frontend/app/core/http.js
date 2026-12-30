/** 统一请求封装：超时、重试、错误归一化。所有页面只走这里，不直接 fetch。 */
import { API_BASE, REQUEST_RETRIES, REQUEST_TIMEOUT_MS } from "./constants.js";

export class HttpError extends Error {
  constructor(message, { status = 0, url = "", payload = null } = {}) {
    super(message);
    this.name = "HttpError";
    this.status = status;
    this.url = url;
    this.payload = payload;
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function buildUrl(path, query) {
  const url = new URL(API_BASE + path, globalThis.location?.origin ?? "http://localhost");
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null || value === "") continue;
      url.searchParams.set(key, String(value));
    }
  }
  return url.pathname + url.search;
}

/**
 * @param {string} path API 路径（不含 /api 前缀）
 * @param {{query?: object, retries?: number, timeoutMs?: number, fetchImpl?: Function, signal?: AbortSignal}} options
 */
export async function requestJson(path, options = {}) {
  const {
    query, retries = REQUEST_RETRIES, timeoutMs = REQUEST_TIMEOUT_MS,
    fetchImpl = globalThis.fetch, signal,
  } = options;
  const url = buildUrl(path, query);
  let lastError = null;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const onAbort = () => controller.abort();
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
    try {
      const response = await fetchImpl(url, {
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (!response.ok) {
        const payload = await safeJson(response);
        const detail = serverMessage(payload);
        const message = detail ? `${detail}（HTTP ${response.status}）` : `请求失败（HTTP ${response.status}）`;
        // 4xx 是确定性失败，重试无意义
        if (response.status < 500) {
          throw new HttpError(message, { status: response.status, url, payload });
        }
        lastError = new HttpError(message, { status: response.status, url, payload });
      } else {
        return await response.json();
      }
    } catch (error) {
      if (error instanceof HttpError && error.status > 0 && error.status < 500) throw error;
      if (signal?.aborted) {
        throw new HttpError("请求已取消", { url });
      }
      lastError = normalizeError(error, url);
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", onAbort);
    }
    if (signal?.aborted) throw new HttpError("请求已取消", { url });
    if (attempt < retries) await sleep(150 * 2 ** attempt);
  }
  throw lastError ?? new HttpError("请求失败", { url });
}

async function safeJson(response) {
  try { return await response.json(); } catch { return null; }
}

/** 后端的 detail 往往带具体原因（如「标的不在快照中」），优先展示它而不是纯状态码。 */
export function serverMessage(payload) {
  const detail = payload?.detail;
  if (typeof detail === "string" && detail.trim()) return detail.trim();
  if (detail && typeof detail === "object") {
    const nested = detail.message ?? detail.msg;
    if (typeof nested === "string" && nested.trim()) return nested.trim();
  }
  if (typeof payload?.message === "string" && payload.message.trim()) return payload.message.trim();
  return null;
}

export function normalizeError(error, url = "") {
  if (error instanceof HttpError) return error;
  if (error?.name === "AbortError") return new HttpError("请求超时，请稍后重试", { url });
  return new HttpError(error?.message ? String(error.message) : "网络异常", { url });
}

export const api = {
  meta: (options) => requestJson("/meta", options),
  quotes: (query, options) => requestJson("/quotes", { ...options, query }),
  quote: (market, symbol, options) => requestJson(`/quotes/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`, options),
  kline: (market, symbol, query, options) => requestJson(`/kline/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`, { ...options, query }),
  indicators: (market, symbol, options) => requestJson(`/indicators/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`, options),
  chinextDividendRatio: (options) => requestJson("/references/chinext-dividend-ratio", options),
  fundamentals: (market, symbol, options) => requestJson(`/fundamentals/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`, options),
  decision: (market, symbol, options) => requestJson(`/decision/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`, options),
  decisionSummary: (symbols, options) => requestJson("/decision/summary", { ...options, query: { symbols: symbols?.length ? symbols.join(",") : undefined } }),
  search: (q, limit = 20, options) => requestJson("/search", { ...options, query: { q, limit } }),
  // 单页工作台（cockpit）：一次取齐首屏 + 策略注册表 + 组合/运维视图
  cockpitBootstrap: (query, options) => requestJson("/cockpit/bootstrap", { ...options, query }),
  positions: (options) => requestJson("/positions", options),
  portfolio: (options) => requestJson("/portfolio", options),
  opsHealth: (options) => requestJson("/ops/health", options),
  opsEvents: (limit = 50, options) => requestJson("/ops/events", { ...options, query: { limit } }),
  strategies: (options) => requestJson("/strategies", options),
  strategy: (id, options) => requestJson(`/strategies/${encodeURIComponent(id)}`, options),
  strategyEvaluate: (id, query, options) => requestJson(`/strategies/${encodeURIComponent(id)}/evaluate`, { ...options, query }),
};
