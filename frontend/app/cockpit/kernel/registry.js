/**
 * 面板注册表：内核唯一认识面板的方式。
 *
 * 内核（grid/layout/cockpit 页）不知道任何具体面板，只持有 id 与规格；
 * 面板自己在 `panels/index.js` 里 `registerPanel(...)`。新增面板 = 新增一个注册，
 * 不需要改 `kernel/*` 或 `cockpit.js`。
 */
import { DEFAULT_PANEL_SIZE, MIN_PANEL, PANEL_GROUPS, PANEL_TITLES } from "../contract.js";

const panels = new Map();
const listeners = new Set();

const isPositiveInt = (value) => Number.isInteger(value) && value > 0;

/** 规格校验：宁可启动时报错，也不要在拖拽时才发现面板是坏的。 */
export function validatePanel(spec) {
  const problems = [];
  if (!spec || typeof spec !== "object") return ["面板规格必须是对象"];
  if (!spec.id || typeof spec.id !== "string") problems.push("缺少 id");
  if (!spec.title && !PANEL_TITLES[spec.id]) problems.push(`缺少 title（${spec.id}）`);
  if (!PANEL_GROUPS.includes(spec.group)) problems.push(`group 必须是 ${PANEL_GROUPS.join("/")} 之一`);
  if (typeof spec.mount !== "function") problems.push("mount 必须是函数");
  if (spec.kind && !["native", "strategy"].includes(spec.kind)) problems.push("kind 只能是 native / strategy");
  const size = spec.size ?? DEFAULT_PANEL_SIZE;
  if (!size || !isPositiveInt(size.w) || !isPositiveInt(size.h)) problems.push("size 必须是 {w,h} 正整数");
  else {
    if (size.w < (spec.minSize?.w ?? MIN_PANEL.w)) problems.push(`size.w 小于 minSize.w（${spec.id}）`);
    if (size.h < (spec.minSize?.h ?? MIN_PANEL.h)) problems.push(`size.h 小于 minSize.h（${spec.id}）`);
    if (size.w > 12) problems.push("size.w 不能超过 12");
  }
  if (spec.dataDeps && !Array.isArray(spec.dataDeps)) problems.push("dataDeps 必须是数组");
  return problems;
}

/**
 * 注册面板。重复 id 直接抛错（静默覆盖会让布局指向错的实现）。
 * @param {import("../contract.js").PanelSpec} spec
 */
export function registerPanel(spec) {
  const problems = validatePanel(spec);
  if (problems.length) throw new Error(`面板注册失败 ${spec?.id ?? "?"}：${problems.join("；")}`);
  if (panels.has(spec.id)) throw new Error(`面板 id 重复注册：${spec.id}`);
  const normalized = Object.freeze({
    kind: "native",
    requiresSymbol: false,
    dataDeps: [],
    minSize: MIN_PANEL,
    size: DEFAULT_PANEL_SIZE,
    ...spec,
    title: spec.title ?? PANEL_TITLES[spec.id],
    size: { ...(spec.size ?? DEFAULT_PANEL_SIZE) },
  });
  panels.set(spec.id, normalized);
  for (const fn of listeners) fn(normalized);
  return normalized;
}

export function getPanel(id) {
  return panels.get(id) ?? null;
}

export function hasPanel(id) {
  return panels.has(id);
}

/** 按注册顺序列出；`group` 过滤用于「添加面板」菜单。 */
export function listPanels({ kind = null, group = null } = {}) {
  return [...panels.values()].filter((spec) => (!kind || spec.kind === kind) && (!group || spec.group === group));
}

export function groupPanels() {
  const out = new Map(PANEL_GROUPS.map((group) => [group, []]));
  for (const spec of panels.values()) {
    if (!out.has(spec.group)) out.set(spec.group, []);
    out.get(spec.group).push(spec);
  }
  return [...out.entries()].filter(([, items]) => items.length);
}

export function onRegister(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** 仅测试用：清空注册表。 */
export function __resetRegistry() {
  panels.clear();
  listeners.clear();
}

export function panelTitle(id) {
  return panels.get(id)?.title ?? PANEL_TITLES[id] ?? id;
}