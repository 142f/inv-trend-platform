/** 基于 hash 的轻量路由：解析、匹配、订阅，无第三方依赖。 */

/** 兼容畸形编码（如 `%zz`）：解码失败时保留原文，避免 URIError 打断路由。 */
export function safeDecode(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export function parseHash(hash = "") {
  const raw = String(hash || "").replace(/^#/, "");
  const [pathPart, searchPart = ""] = raw.split("?");
  const segments = pathPart.split("/").filter(Boolean).map(safeDecode);
  return { segments, query: Object.fromEntries(new URLSearchParams(searchPart)) };
}

/**
 * 路由表：{ name, pattern: string[] }，pattern 中 ":x" 为参数位。
 * @returns {{name: string, params: object}|null}
 */
export function matchRoute(segments, table) {
  for (const route of table) {
    if (route.pattern.length !== segments.length) continue;
    const params = {};
    let ok = true;
    for (let i = 0; i < route.pattern.length; i += 1) {
      const part = route.pattern[i];
      if (part.startsWith(":")) params[part.slice(1)] = segments[i];
      else if (part !== segments[i]) { ok = false; break; }
    }
    if (ok) return { name: route.name, params };
  }
  return null;
}

export function toHash(name, params = {}, query = {}) {
  const routes = {
    overview: ["overview"], detail: ["stock", params.market, params.symbol],
    kline: ["kline", params.market, params.symbol], watchlist: ["watchlist"], search: ["search"],
    cockpit: ["cockpit"],
  };
  // 路径段必须重新编码：symbol 可能含点号、中文或保留字符
  const base = (routes[name] ?? ["overview"]).filter(Boolean).map((part) => encodeURIComponent(String(part))).join("/");
  const qs = new URLSearchParams(Object.entries(query).filter(([, v]) => v !== undefined && v !== "" && v !== null)).toString();
  return `#/${base}${qs ? `?${qs}` : ""}`;
}

/** 把视图状态同步到 hash query（不触发 hashchange，复制链接即可还原视图）。 */
export function replaceQuery(updates, win = globalThis) {
  const { segments, query } = parseHash(win.location?.hash ?? "");
  const merged = { ...query };
  for (const [key, value] of Object.entries(updates ?? {})) {
    if (value === undefined || value === null || value === "") delete merged[key];
    else merged[key] = String(value);
  }
  const qs = new URLSearchParams(merged).toString();
  // 段已解码，回写前必须逐段重新编码，否则 `%2F`/`%3F` 会破坏路由
  const path = segments.map((segment) => encodeURIComponent(segment)).join("/");
  const next = `#/${path}${qs ? `?${qs}` : ""}`;
  win.history?.replaceState?.(null, "", next);
  return next;
}

export const ROUTE_TABLE = Object.freeze([
  // 单页工作台：所有能力收编成一页面板，旧路由仍然各自可用（见 README 的「深链对照表」）
  { name: "cockpit", pattern: ["cockpit"] },
  { name: "overview", pattern: ["overview"] },
  { name: "detail", pattern: ["stock", ":market", ":symbol"] },
  // 旧深链兼容：历史上文档/书签使用 #/detail/<market>/<symbol>
  { name: "detail", pattern: ["detail", ":market", ":symbol"] },
  { name: "kline", pattern: ["kline", ":market", ":symbol"] },
  { name: "watchlist", pattern: ["watchlist"] },
  { name: "search", pattern: ["search"] },
]);

export function createRouter({ mount, routes = ROUTE_TABLE, win = globalThis }) {
  let current = null;
  const resolve = () => {
    let matched = null;
    try {
      const { segments, query } = parseHash(win.location.hash);
      const resolved = matchRoute(segments.length ? segments : ["overview"], routes) ?? { name: "overview", params: {} };
      matched = { ...resolved, query };
    } catch {
      // 路由解析自身出错时也必须给出可用页面，不能让监听器抛异常
      matched = { name: "overview", params: {}, query: {} };
    }
    current = matched;
    try {
      mount(current);
    } catch (error) {
      if (globalThis.console?.error) globalThis.console.error("路由挂载失败", error);
    }
    return current;
  };
  win.addEventListener("hashchange", resolve);
  resolve();
  return { resolve, getCurrent: () => current };
}
