/**
 * 栅格渲染层：只做「把布局画出来 + 把用户手势翻成 reducer 动作」。
 *
 * 分工：
 * * 布局计算全在 `layout.js`（纯函数、有测试）；
 * * 这里只管 DOM、指针手势与读屏/键盘可达性；
 * * 面板内容由注册表里的 `mount()` 提供，本文件不认识任何具体面板。
 *
 * 手势同时支持 PointerEvent 与 MouseEvent（老浏览器/自动化为空时降级），
 * 并把内部三个钩子 `beginDrag / dragTo / endDrag` 暴露出来，便于在 node 里
 * 直接驱动「拖拽换位」而不用真造浏览器事件。
 */
import { GRID_COLUMNS, PANEL_TITLES, ROW_HEIGHT_PX } from "../contract.js";
import { h } from "../../core/dom.js";
import { getPanel } from "./registry.js";

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

/** 尺寸写回：浏览器走 style，node 测试垫片没有 style 对象时退化为内联 style 属性。 */
function setSpan(node, w, h) {
  if (!node) return;
  if (node.style) {
    node.style.gridColumn = `span ${w}`;
    node.style.gridRow = `span ${h}`;
  } else {
    node.setAttribute?.("style", `grid-column: span ${w}; grid-row: span ${h};`);
  }
}

/**
 * @param {HTMLElement} container
 * @param {{
 *   layout: import("../contract.js").Layout,
 *   onAction: (action: object) => void,
 *   mountPanel: (id: string, body: HTMLElement, host: HTMLElement) => void,
 *   unmountPanel: (id: string) => void,
 *   measure?: (el: any) => {left:number,top:number,width:number,height:number},
 * }} options
 */
export function createGrid(container, options) {
  const { onAction, mountPanel, unmountPanel } = options;
  const measure = options.measure ?? ((el) => (el?.getBoundingClientRect ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 }));

  let layout = options.layout;
  /** @type {Map<string, {host: HTMLElement, body: HTMLElement, spec: object}>} */
  const mounted = new Map();
  let drag = null;
  let resize = null;

  const root = h("div", { class: "cp-grid", role: "list", "aria-label": "工作台面板栅格" });
  container.replaceChildren(root);

  const gridMetrics = () => {
    const rect = measure(root);
    const width = rect.width || 1200; // 无布局信息时给一个可用默认，保证 12 列换算不为 0
    return { left: rect.left || 0, top: rect.top || 0, width, col: width / GRID_COLUMNS };
  };

  const visibleIds = () => layout.panels.filter((panel) => !panel.hidden).map((panel) => panel.id);

  function panelNode(id) {
    return mounted.get(id)?.host ?? null;
  }

  function headerFor(panel, spec) {
    const title = spec?.title ?? PANEL_TITLES[panel.id] ?? panel.id;
    const legacy = typeof spec?.legacyPath === "function" ? spec.legacyPath : null;
    const buttons = [
      h("button", {
        type: "button", class: "cp-panel__btn", title: panel.collapsed ? "展开面板" : "折叠面板",
        "aria-label": `${panel.collapsed ? "展开" : "折叠"} ${title}`,
        text: panel.collapsed ? "▸" : "▾",
        onclick: (event) => { event?.stopPropagation?.(); onAction({ type: "toggleCollapse", id: panel.id }); },
      }),
      h("button", {
        type: "button", class: "cp-panel__btn", title: "上移一位", "aria-label": `把 ${title} 上移一位`,
        text: "↑",
        onclick: (event) => { event?.stopPropagation?.(); onAction({ type: "moveBy", id: panel.id, delta: -1 }); },
      }),
      h("button", {
        type: "button", class: "cp-panel__btn", title: "下移一位", "aria-label": `把 ${title} 下移一位`,
        text: "↓",
        onclick: (event) => { event?.stopPropagation?.(); onAction({ type: "moveBy", id: panel.id, delta: 1 }); },
      }),
      legacy ? h("a", { class: "cp-panel__btn", href: legacy, title: "以整页方式打开（旧路由）", "aria-label": `以整页方式打开 ${title}`, text: "↗" }) : null,
      h("button", {
        type: "button", class: "cp-panel__btn", title: "隐藏面板（可从「隐藏的面板」恢复）", "aria-label": `隐藏 ${title}`,
        text: "×",
        onclick: (event) => { event?.stopPropagation?.(); onAction({ type: "hide", id: panel.id }); },
      }),
    ].filter(Boolean);
    return h("header", {
      class: "cp-panel__head",
      "data-drag-handle": "1",
      title: `${title}：按住标题拖动换位`,
    },
    h("span", { class: "cp-panel__grip", "aria-hidden": "true", text: "⠿" }),
    h("span", { class: "cp-panel__title", text: title }),
    h("span", { class: "cp-panel__actions" }, ...buttons));
  }

  function attachDrag(host, id) {
    // 浏览器用 querySelector；node 测试垫片只有 children 数组，两路都试一遍
    const head = (typeof host.querySelector === "function" ? host.querySelector(".cp-panel__head") : null)
      ?? [...(host.children ?? [])].find((node) => String(node?.className ?? "").includes("cp-panel__head"))
      ?? null;
    const handle = head ?? host;
    const downType = globalThis.PointerEvent ? "pointerdown" : "mousedown";
    handle.addEventListener?.(downType, (event) => {
      // 按钮/链接上的按下不触发拖拽，否则点折叠会顺手移动面板
      const tag = String(event?.target?.tagName ?? "").toUpperCase();
      if (tag === "BUTTON" || tag === "A") return;
      if (event?.button !== undefined && event.button !== 0) return;
      event.preventDefault?.();
      // 必须走 api.beginDrag：裸调用 beginDrag 在浏览器里是 ReferenceError（node 测试垫片测不到）
      api.beginDrag(id, { x: event.clientX ?? 0, y: event.clientY ?? 0 });
    });
  }

  /** 命中测试：返回「插到第几个可见面板之前」。
   *  规则：按可见顺序找**第一个中线在指针下方**的面板，插到它前面；都没有就放到末尾。
   *  纯纵向判定（工作台是自上而下的主流布局），避免「在宽面板上半区松手却按最近中心
   *  插到隔壁面板之后」这种反直觉结果。 */
  function targetIndexFor(point) {
    const ids = visibleIds();
    const y = point?.y ?? 0;
    for (let index = 0; index < ids.length; index += 1) {
      const node = panelNode(ids[index]);
      if (!node) continue;
      const rect = measure(node);
      const centerY = (rect.top ?? 0) + (rect.height ?? ROW_HEIGHT_PX) / 2;
      if (y < centerY) return index;
    }
    return Math.max(0, ids.length);
  }

  function paintDragTarget(index) {
    const nodes = visibleIds().map(panelNode).filter(Boolean);
    // 被拖拽的面板要保留 is-dragging（否则拖起来像没点中，没有任何视觉反馈）
    const draggingId = drag?.id ?? null;
    nodes.forEach((node, position) => {
      if (node.className === undefined) return;
      const id = node.getAttribute?.("data-panel-id");
      const classes = String(node.className).split(/\s+/)
        .filter((name) => name && name !== "is-drop-target" && name !== "is-dragging");
      if (position === index) classes.push("is-drop-target");
      if (id && id === draggingId) classes.push("is-dragging");
      node.className = classes.join(" ");
    });
  }

  const api = {
    /** 开始拖拽某面板（自动化/测试直接调用）。 */
    beginDrag(id, point) {
      if (!mounted.has(id)) return false;
      drag = { id, point, index: visibleIds().indexOf(id) };
      const node = panelNode(id);
      if (node?.className !== undefined) node.className = `${node.className} is-dragging`.trim();
      return true;
    },
    /** 拖拽过程中更新目标位置（返回当前目标索引，便于测试断言）。 */
    dragTo(point) {
      if (!drag) return null;
      drag.point = point;
      drag.index = targetIndexFor(point);
      paintDragTarget(drag.index);
      return drag.index;
    },
    /** 结束拖拽：把移动动作交给 reducer。 */
    endDrag() {
      if (!drag) return null;
      const { id, index } = drag;
      drag = null;
      paintDragTarget(-1);
      onAction({ type: "move", id, toIndex: index });
      return index;
    },
    beginResize(id, point) {
      if (!mounted.has(id)) return false;
      const node = panelNode(id);
      const rect = measure(node);
      resize = { id, start: point, base: { w: layout.panels.find((panel) => panel.id === id)?.w ?? 6, h: layout.panels.find((panel) => panel.id === id)?.h ?? 3 }, size: { w: rect.width ?? 0, h: rect.height ?? 0 } };
      return true;
    },
    resizeTo(point) {
      if (!resize) return null;
      const { col } = gridMetrics();
      const spec = getPanel(resize.id);
      const min = spec?.minSize ?? { w: 3, h: 2 };
      const dw = ((point.x ?? 0) - (resize.start.x ?? 0)) / (col || 1);
      const dh = ((point.y ?? 0) - (resize.start.y ?? 0)) / ROW_HEIGHT_PX;
      const w = clamp(Math.round(resize.base.w + dw), min.w, GRID_COLUMNS);
      const hh = clamp(Math.round(resize.base.h + dh), Math.max(1, min.h), 24);
      resize.pending = { w, h: hh };
      const node = panelNode(resize.id);
      setSpan(node, w, hh);
      return resize.pending;
    },
    endResize() {
      if (!resize) return null;
      const pending = resize.pending;
      const { id } = resize;
      resize = null;
      if (pending) onAction({ type: "resize", id, ...pending });
      return pending;
    },
    elementFor: (id) => panelNode(id),
    bodyFor: (id) => mounted.get(id)?.body ?? null,
    visibleIds,
    getLayout: () => layout,
    destroy() {
      for (const id of [...mounted.keys()]) unmountPanel(id);
      mounted.clear();
      container.replaceChildren();
    },
  };

  function buildPanel(panel) {
    const spec = getPanel(panel.id);
    const body = h("div", { class: "cp-panel__body", "data-panel-body": panel.id });
    const host = h("section", {
      class: `cp-panel${panel.collapsed ? " is-collapsed" : ""}${spec ? "" : " is-missing"}`,
      "data-panel-id": panel.id,
      role: "listitem",
      tabindex: "-1",
      "aria-label": spec?.title ?? PANEL_TITLES[panel.id] ?? panel.id,
    });
    setSpan(host, panel.w, panel.collapsed ? 1 : panel.h);
    host.append(headerFor(panel, spec));
    if (spec) {
      host.append(body);
      const grip = h("div", {
        class: "cp-panel__resize", title: "拖动改变尺寸", role: "separator", "aria-label": "调整面板尺寸", tabindex: "0",
      });
      const downType = globalThis.PointerEvent ? "pointerdown" : "mousedown";
      grip.addEventListener?.(downType, (event) => {
        event.preventDefault?.();
        event.stopPropagation?.();
        api.beginResize(panel.id, { x: event.clientX ?? 0, y: event.clientY ?? 0 });
      });
      host.append(grip);
      mountPanel(panel.id, body, host);
    } else {
      host.append(h("div", { class: "cp-panel__body cp-state", text: `面板「${panel.id}」未注册：可以在「添加面板」里换一个。` }));
    }
    mounted.set(panel.id, { host, body, spec, collapsed: Boolean(panel.collapsed) });
    attachDrag(host, panel.id);
    return host;
  }

  function render() {
    const ids = layout.panels.filter((panel) => !panel.hidden).map((panel) => panel.id);
    // 1) 卸载已移除/隐藏的面板
    for (const [id, entry] of [...mounted.entries()]) {
      if (!ids.includes(id)) {
        unmountPanel(id);
        if (typeof entry.host.remove === "function") entry.host.remove();
        else entry.host.parentNode?.removeChild?.(entry.host);
        mounted.delete(id);
      }
    }
    // 2) 按新顺序补/挂，已存在只更新尺寸类，不重挂（避免缩放就重新取数）
    const nodes = [];
    for (const id of ids) {
      const panel = layout.panels.find((item) => item.id === id);
      if (!panel) continue;
      const entry = mounted.get(id);
      if (!entry) {
        nodes.push(buildPanel(panel));
        continue;
      }
      setSpan(entry.host, panel.w, panel.collapsed ? 1 : panel.h);
      if (entry.host.className !== undefined) {
        const classes = String(entry.host.className).split(/\s+/).filter((name) => name && name !== "is-collapsed");
        if (panel.collapsed) classes.push("is-collapsed");
        entry.host.className = classes.join(" ");
      }
      // 折叠状态变了要重画标题栏，否则按钮文案/箭头停在「折叠面板」上（点了没反应的错觉）
      if (Boolean(panel.collapsed) !== Boolean(entry.collapsed)) {
        entry.collapsed = Boolean(panel.collapsed);
        const oldHead = [...(entry.host.children ?? [])].find((node) => String(node?.className ?? "").includes("cp-panel__head"));
        const newHead = headerFor(panel, entry.spec);
        if (oldHead && typeof entry.host.replaceChild === "function") entry.host.replaceChild(newHead, oldHead);
        else if (oldHead && typeof entry.host.insertBefore === "function") { entry.host.insertBefore(newHead, oldHead); oldHead.remove?.(); }
        else if (oldHead && Array.isArray(entry.host.children)) entry.host.children[entry.host.children.indexOf(oldHead)] = newHead;
      }
      nodes.push(entry.host);
    }
    root.replaceChildren(...nodes);
  }

  function update(nextLayout) {
    layout = nextLayout;
    render();
    return api;
  }

  function focusPanel(id) {
    const node = panelNode(id);
    if (!node) return false;
    node.classList?.add?.("is-focused");
    node.scrollIntoView?.({ block: "start", behavior: "smooth" });
    try { node.focus?.({ preventScroll: true }); } catch { /* 老浏览器忽略 */ }
    if (globalThis.setTimeout) globalThis.setTimeout(() => node.classList?.remove?.("is-focused"), 1600);
    return true;
  }

  // 全局拖动：move/up 挂在 document 上，指针离开面板也能继续（拖到屏幕边也能换位）
  const doc = globalThis.document;
  const moveType = globalThis.PointerEvent ? "pointermove" : "mousemove";
  const upType = globalThis.PointerEvent ? "pointerup" : "mouseup";
  const onMove = (event) => {
    if (drag) api.dragTo({ x: event.clientX ?? 0, y: event.clientY ?? 0 });
    else if (resize) api.resizeTo({ x: event.clientX ?? 0, y: event.clientY ?? 0 });
  };
  const onUp = () => {
    if (drag) api.endDrag();
    if (resize) api.endResize();
  };
  doc?.addEventListener?.(moveType, onMove);
  doc?.addEventListener?.(upType, onUp);

  render();

  return {
    ...api,
    update,
    focusPanel,
    destroy() {
      doc?.removeEventListener?.(moveType, onMove);
      doc?.removeEventListener?.(upType, onUp);
      api.destroy();
    },
  };
}