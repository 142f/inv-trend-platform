/**
 * 布局持久化：localStorage 多预设 + 导入导出 JSON + 损坏自愈。
 *
 * 存的是「布局集合」：{version, active, layouts:{[名字]: Layout}}。
 * 任何读失败都必须返回可用默认值，绝不让工作台因为一段坏 JSON 打不开。
 */
import { LAYOUT_VERSION, PRESET_NAMES, STORAGE_KEY } from "../contract.js";
import { deserialize, layoutFromPreset, serialize } from "./layout.js";

const EMPTY = () => ({ version: LAYOUT_VERSION, active: "盯盘", layouts: {}, problems: [] });

/** 读：坏数据只记 problems，不抛错。 */
export function loadStore(storage, isKnown = () => true) {
  if (!storage?.getItem) return { ...EMPTY(), problems: ["当前环境没有 localStorage，布局不会保存"] };
  let raw = null;
  try { raw = storage.getItem(STORAGE_KEY); } catch { return { ...EMPTY(), problems: ["localStorage 不可读（可能是隐私模式）"] }; }
  if (!raw) return EMPTY();
  let data = null;
  try { data = JSON.parse(raw); } catch { return { ...EMPTY(), problems: ["已保存的布局 JSON 损坏，已回退默认"] }; }
  if (!data || typeof data !== "object" || Array.isArray(data)) return { ...EMPTY(), problems: ["已保存的布局结构异常，已回退默认"] };
  const problems = [];
  const layouts = {};
  for (const [name, value] of Object.entries(data.layouts ?? {})) {
    const { layout, problems: nested } = deserialize(value, isKnown);
    if (layout) layouts[name] = { ...layout, name };
    else problems.push(`布局「${name}」不可用：${nested.join("；")}`);
    for (const item of nested) problems.push(`布局「${name}」：${item}`);
  }
  const active = typeof data.active === "string" && (layouts[data.active] || PRESET_NAMES.includes(data.active)) ? data.active : "盯盘";
  return { version: LAYOUT_VERSION, active, layouts, problems };
}

export function saveStore(storage, store) {
  if (!storage?.setItem) return { ok: false, reason: "当前环境没有 localStorage" };
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify({
      version: LAYOUT_VERSION,
      active: store.active,
      layouts: Object.fromEntries(Object.entries(store.layouts ?? {}).map(([name, layout]) => [name, serialize(layout)])),
    }));
    return { ok: true };
  } catch (error) {
    return { ok: false, reason: `保存失败：${error?.message ?? error}` };
  }
}

/** 保存一份布局并设为当前（同名覆盖）。 */
export function saveLayout(storage, layout) {
  const store = loadStore(storage, () => true);
  const next = {
    ...store,
    active: layout.name,
    layouts: { ...store.layouts, [layout.name]: serialize(layout) },
  };
  return { ...saveStore(storage, next), store: next };
}

export function setActive(storage, name) {
  const store = loadStore(storage, () => true);
  const next = { ...store, active: name };
  return { ...saveStore(storage, next), store: next };
}

export function deleteLayout(storage, name) {
  const store = loadStore(storage, () => true);
  if (!store.layouts[name]) return { ok: false, reason: `布局「${name}」不存在`, store };
  const layouts = { ...store.layouts };
  delete layouts[name];
  const active = store.active === name ? (Object.keys(layouts)[0] ?? "盯盘") : store.active;
  const next = { ...store, layouts, active };
  return { ...saveStore(storage, next), store: next };
}

/** 导出：单份布局（默认）或整个集合，都是可直接再导入的 JSON 文本。 */
export function exportLayout(layout, { pretty = true } = {}) {
  return JSON.stringify(serialize(layout), null, pretty ? 2 : 0);
}

export function exportStore(store) {
  return JSON.stringify({
    version: LAYOUT_VERSION,
    active: store.active,
    layouts: Object.fromEntries(Object.entries(store.layouts ?? {}).map(([name, layout]) => [name, serialize(layout)])),
  }, null, 2);
}

/**
 * 导入：既接受单份布局，也接受整个集合（带 layouts 字段）。
 * 返回的 problems 要在 UI 上显示——静默丢面板比报错更糟。
 */
export function importLayout(storage, text, isKnown = () => true) {
  let data = null;
  try { data = JSON.parse(String(text)); } catch { return { ok: false, problems: ["导入失败：不是合法 JSON"] }; }
  const store = loadStore(storage, isKnown);
  const problems = [];

  if (data && typeof data === "object" && data.layouts && typeof data.layouts === "object") {
    const layouts = { ...store.layouts };
    for (const [name, value] of Object.entries(data.layouts)) {
      const parsed = deserialize(value, isKnown);
      if (parsed.layout) layouts[name] = { ...parsed.layout, name };
      else problems.push(`布局「${name}」导入失败：${parsed.problems.join("；")}`);
      for (const item of parsed.problems) if (parsed.layout) problems.push(`布局「${name}」：${item}`);
    }
    const active = typeof data.active === "string" && layouts[data.active] ? data.active : store.active;
    const next = { ...store, layouts, active, problems: [] };
    const saved = saveStore(storage, next);
    return { ok: saved.ok, problems: saved.ok ? problems : [...problems, saved.reason], layout: layouts[active], store: next };
  }

  const parsed = deserialize(data, isKnown);
  if (!parsed.layout) return { ok: false, problems: parsed.problems };
  const layout = { ...parsed.layout, name: parsed.layout.name === "自定义" ? `导入 ${new Date().toLocaleString("zh-CN")}` : parsed.layout.name };
  const next = { ...store, active: layout.name, layouts: { ...store.layouts, [layout.name]: layout }, problems: [] };
  const saved = saveStore(storage, next);
  return {
    ok: saved.ok,
    problems: [...parsed.problems, ...(saved.ok ? [] : [saved.reason])],
    layout,
    store: next,
  };
}

/** 恢复默认：清掉本地集合，回到「盯盘」预设。 */
export function resetStore(storage, isKnown = () => true) {
  try { storage?.removeItem?.(STORAGE_KEY); } catch { /* 清不掉也继续用内存默认值 */ }
  const { layout } = layoutFromPreset("盯盘", isKnown);
  return { store: { ...EMPTY(), active: "盯盘" }, layout };
}

/** 当前生效布局：内存里有就用内存，否则按 store.active 取，再否则预设。 */
export function resolveActiveLayout(store, isKnown = () => true) {
  const saved = store?.layouts?.[store.active];
  if (saved) return saved;
  return layoutFromPreset(PRESET_NAMES.includes(store?.active) ? store.active : "盯盘", isKnown).layout;
}