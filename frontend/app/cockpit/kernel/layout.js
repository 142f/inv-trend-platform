/**
 * 布局引擎：纯函数，不碰 DOM / localStorage。
 *
 * 所有交互（拖拽、缩放、显隐、增删、切预设、导入导出）都必须经过这里的 reducer，
 * 这样「布局是否正确」可以在 node 里直接测，而不用模拟浏览器。
 */
import {
  DEFAULT_PANEL_SIZE, GRID_COLUMNS, LAYOUT_VERSION, MIN_PANEL, PRESETS,
} from "../contract.js";

const clampInt = (value, min, max, fallback) => {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(max, Math.max(min, Math.round(num)));
};

/** 单个布局项的规范化：宽度 1..12、高度 ≥1、顺序保留。 */
export function normalizePanel(panel, spec = null) {
  const min = spec?.minSize ?? MIN_PANEL;
  const fallback = spec?.size ?? DEFAULT_PANEL_SIZE;
  return {
    id: String(panel.id),
    w: clampInt(panel.w, min.w, GRID_COLUMNS, fallback.w),
    h: clampInt(panel.h, Math.max(1, min.h), 24, fallback.h),
    ...(panel.collapsed ? { collapsed: true } : {}),
    ...(panel.hidden ? { hidden: true } : {}),
  };
}

export function createLayout(name = "盯盘", panels = []) {
  return {
    version: LAYOUT_VERSION,
    name: String(name),
    panels: panels.map((panel) => normalizePanel(panel)),
    updatedAt: new Date().toISOString(),
  };
}

const touch = (layout, panels) => ({
  ...layout,
  panels,
  updatedAt: new Date().toISOString(),
});

export function indexOf(layout, id) {
  return layout.panels.findIndex((panel) => panel.id === id);
}

export function findPanel(layout, id) {
  return layout.panels.find((panel) => panel.id === id) ?? null;
}

export const visiblePanels = (layout) => layout.panels.filter((panel) => !panel.hidden);
export const hiddenPanels = (layout) => layout.panels.filter((panel) => panel.hidden);

/**
 * 拖拽换位：把 `id` 移到 `toIndex`（0 基，按可见面板顺序）。
 * 目标越界自动夹到两端；id 不存在时原样返回（幂等，不抛错）。
 */
export function movePanel(layout, id, toIndex) {
  const from = indexOf(layout, id);
  if (from < 0) return layout;
  const panels = layout.panels.slice();
  const [moved] = panels.splice(from, 1);
  const target = clampInt(toIndex, 0, panels.length, panels.length);
  panels.splice(target, 0, moved);
  return touch(layout, panels);
}

/** 键盘/按钮位移：正数向后，负数向前。 */
export function movePanelBy(layout, id, delta) {
  const from = indexOf(layout, id);
  if (from < 0) return layout;
  return movePanel(layout, id, from + Math.round(Number(delta) || 0));
}

/** 缩放：按面板 minSize/maxSize 夹紧；非法输入返回原布局（不产生半坏状态）。 */
export function resizePanel(layout, id, size, spec = null) {
  const from = indexOf(layout, id);
  if (from < 0 || !size) return layout;
  const min = spec?.minSize ?? MIN_PANEL;
  const max = spec?.maxSize ?? { w: GRID_COLUMNS, h: 24 };
  const next = normalizePanel({
    ...layout.panels[from],
    w: clampInt(size.w, min.w, max.w, layout.panels[from].w),
    h: clampInt(size.h, Math.max(1, min.h), max.h, layout.panels[from].h),
  }, spec);
  if (next.w === layout.panels[from].w && next.h === layout.panels[from].h) return layout;
  const panels = layout.panels.slice();
  panels[from] = next;
  return touch(layout, panels);
}

export function toggleCollapse(layout, id) {
  const from = indexOf(layout, id);
  if (from < 0) return layout;
  const panels = layout.panels.slice();
  const panel = { ...panels[from] };
  if (panel.collapsed) delete panel.collapsed;
  else panel.collapsed = true;
  panels[from] = panel;
  return touch(layout, panels);
}

export function setHidden(layout, id, hidden) {
  const from = indexOf(layout, id);
  if (from < 0) return layout;
  const panels = layout.panels.slice();
  const panel = { ...panels[from] };
  if (hidden) panel.hidden = true;
  else delete panel.hidden;
  panels[from] = panel;
  return touch(layout, panels);
}

export const hidePanel = (layout, id) => setHidden(layout, id, true);
export const showPanel = (layout, id) => setHidden(layout, id, false);

/** 添加面板：已存在则只是取消隐藏（不产生重复 id）。 */
export function addPanel(layout, spec) {
  if (!spec?.id) return layout;
  if (indexOf(layout, spec.id) >= 0) return showPanel(layout, spec.id);
  return touch(layout, [...layout.panels, normalizePanel({ id: spec.id, ...(spec.size ?? DEFAULT_PANEL_SIZE) }, spec)]);
}

export function removePanel(layout, id) {
  if (indexOf(layout, id) < 0) return layout;
  return touch(layout, layout.panels.filter((panel) => panel.id !== id));
}

export function renameLayout(layout, name) {
  return { ...layout, name: String(name || layout.name), updatedAt: new Date().toISOString() };
}

/**
 * 从预设生成布局。`isKnown(id)` 用于过滤「预设里有、但当前没注册」的面板
 * （例如策略注册表被裁剪），被裁掉的同时返回 dropped 列表以便页面提示。
 */
export function layoutFromPreset(name, isKnown = () => true) {
  const preset = PRESETS[name] ?? PRESETS.盯盘;
  const dropped = [];
  const panels = [];
  for (const item of preset) {
    if (!isKnown(item.id)) { dropped.push(item.id); continue; }
    panels.push(normalizePanel(item));
  }
  return { layout: createLayout(PRESETS[name] ? name : "盯盘", panels), dropped };
}

export function applyPreset(layout, name, isKnown = () => true) {
  const { layout: next, dropped } = layoutFromPreset(name, isKnown);
  return { layout: next, dropped };
}

/** 序列化：稳定字段顺序，便于 diff 与导出。 */
export function serialize(layout) {
  return {
    version: LAYOUT_VERSION,
    name: layout.name,
    updatedAt: layout.updatedAt,
    panels: layout.panels.map((panel) => ({
      id: panel.id,
      w: panel.w,
      h: panel.h,
      ...(panel.collapsed ? { collapsed: true } : {}),
      ...(panel.hidden ? { hidden: true } : {}),
    })),
  };
}

/**
 * 反序列化：任何字段坏了都不抛错，逐项修复并收集 problems。
 * 未知版本只提示、不拒绝（布局是展示层数据，丢不起用户排好的顺序）。
 */
export function deserialize(raw, isKnown = () => true) {
  const problems = [];
  let data = raw;
  if (typeof raw === "string") {
    try { data = JSON.parse(raw); } catch { return { layout: null, problems: ["JSON 解析失败"] }; }
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return { layout: null, problems: ["布局必须是对象"] };
  if (Number(data.version) !== LAYOUT_VERSION) problems.push(`布局版本 ${data.version ?? "缺失"} 与当前 ${LAYOUT_VERSION} 不同，已按当前版本读取`);
  const seen = new Set();
  const panels = [];
  for (const item of Array.isArray(data.panels) ? data.panels : []) {
    const id = typeof item === "string" ? item : item?.id;
    if (!id || typeof id !== "string") { problems.push("跳过缺少 id 的面板项"); continue; }
    if (seen.has(id)) { problems.push(`重复面板 ${id} 已合并`); continue; }
    if (!isKnown(id)) { problems.push(`未注册的面板 ${id} 已跳过`); continue; }
    seen.add(id);
    panels.push(normalizePanel(typeof item === "string" ? { id } : item));
  }
  if (!panels.length) problems.push("布局内没有可用面板，已回退默认预设");
  return {
    layout: panels.length ? { version: LAYOUT_VERSION, name: String(data.name || "自定义"), panels, updatedAt: String(data.updatedAt || new Date().toISOString()) } : null,
    problems,
  };
}

/** 布局摘要（保存/切换时显示「n 个面板，其中 m 个隐藏」）。 */
export function summarize(layout) {
  const hidden = layout.panels.filter((panel) => panel.hidden).length;
  const collapsed = layout.panels.filter((panel) => panel.collapsed).length;
  return { count: layout.panels.length, hidden, collapsed, visible: layout.panels.length - hidden };
}

/** 完整性检查：给测试与「恢复默认」前的防御用。 */
export function validateLayout(layout, isKnown = () => true) {
  const problems = [];
  if (!layout || !Array.isArray(layout.panels)) return ["布局缺少 panels"];
  const seen = new Set();
  for (const panel of layout.panels) {
    if (seen.has(panel.id)) problems.push(`重复面板 ${panel.id}`);
    seen.add(panel.id);
    if (!isKnown(panel.id)) problems.push(`未注册面板 ${panel.id}`);
    if (!(panel.w >= 1 && panel.w <= GRID_COLUMNS)) problems.push(`${panel.id} 宽度越界 ${panel.w}`);
    if (!(panel.h >= 1)) problems.push(`${panel.id} 高度越界 ${panel.h}`);
  }
  return problems;
}