/**
 * 单页工作台（cockpit）：把原有 6 个页面 + 策略面板收编成一页可自由排布的面板。
 *
 * 职责边界（重要）：
 * * 本文件只做「装配」：读布局 → 画工具栏 → 把面板交给注册表 → 把动作交给 reducer；
 * * 不实现任何业务取数，也不认识任何具体面板 id（全部来自注册表）；
 * * 旧路由（`#/overview`、`#/watchlist`、`#/stock/...`、`#/kline/...`）继续由原页面渲染，
 *   工作台只在自己的深链里定位面板（`#/cockpit?focus=...`）。
 */
import { PRESET_NAMES } from "./contract.js";
import { h } from "../core/dom.js";
import { replaceQuery } from "../core/router.js";
import { api } from "../core/http.js";
import { marketLabel } from "../core/format.js";
import { renderEmptyState, renderErrorBox } from "../components/states.js";
import { createGrid } from "./kernel/grid.js";
import {
  addPanel, applyPreset, layoutFromPreset, movePanel, movePanelBy, removePanel,
  resizePanel, summarize, toggleCollapse, hidePanel,
} from "./kernel/layout.js";
import { groupPanels, getPanel, listPanels } from "./kernel/registry.js";
import {
  deleteLayout, exportLayout, importLayout, loadStore, resetStore, resolveActiveLayout,
  saveLayout, saveStore, setActive,
} from "./kernel/storage.js";
import { focusPanelInLayout, resolveCockpitIntent } from "./kernel/deeplink.js";
import "./panels/index.js";

const isKnown = (id) => Boolean(getPanel(id));

/** 标的键：`US:AAPL`。 */
const symbolKey = (symbol) => (symbol?.market && symbol?.symbol ? `${symbol.market}:${symbol.symbol}` : "");

const parseSymbolText = (text) => {
  const raw = String(text ?? "").trim();
  if (!raw) return null;
  const [market, ...rest] = raw.includes(":") ? raw.split(":") : raw.split(/\s+/);
  const symbol = rest.join("").replace(/\s+/g, "");
  if (!symbol) return null;
  const upper = String(market).toUpperCase();
  return { market: ["A", "HK", "US"].includes(upper) ? upper : "A", symbol: symbol.toUpperCase() };
};

export async function renderCockpit(mount, appCtx) {
  const storage = globalThis.localStorage;
  const query = appCtx.query ?? {};
  const intent = resolveCockpitIntent(query, isKnown);
  const state = appCtx.getState?.() ?? { meta: appCtx.meta ?? null, watchlist: appCtx.watchlist ?? [], chartState: appCtx.chartState ?? { period: "6M", indicators: ["MA"] } };

  let store = loadStore(storage, isKnown);
  const notices = [...intent.problems, ...(store.problems ?? [])];
  let layout = resolveActiveLayout(store, isKnown);
  if (intent.layoutName) layout = layoutFromPreset(intent.layoutName, isKnown).layout;
  if (intent.focus) layout = focusPanelInLayout(layout, intent.focus, { get: getPanel }, isKnown);

  const firstWatch = (state.watchlist ?? [])[0] ?? null;
  let symbol = intent.symbol
    ? { market: intent.market || "A", symbol: intent.symbol.toUpperCase() }
    : (firstWatch ? { market: firstWatch.market, symbol: firstWatch.symbol } : { market: "A", symbol: "600519" });

  const cleanups = new Map();
  let grid = null;
  let saveTimer = null;

  const page = h("div", { class: "page page--cockpit" });
  const noticeBox = h("div", { class: "cp-notices", role: "status", "aria-live": "polite" });
  const symbolLabelEl = h("span", { class: "cp-toolbar__symbol", text: "" });
  const layoutLabelEl = h("span", { class: "cp-toolbar__layout", text: "" });
  const hiddenBox = h("div", { class: "cp-hidden" });
  const gridHost = h("div", { class: "cp-grid-host" });

  const showNotice = (message, tone = "info") => {
    if (!message) return;
    noticeBox.append(h("div", { class: `cp-notice cp-notice--${tone}`, text: String(message) }));
    if (globalThis.setTimeout) globalThis.setTimeout(() => { noticeBox.replaceChildren(); }, 6000);
  };

  const persist = () => {
    const saved = saveLayout(storage, layout);
    if (!saved.ok) showNotice(saved.reason ?? "布局保存失败", "warn");
  };

  const scheduleSave = () => {
    if (saveTimer) globalThis.clearTimeout?.(saveTimer);
    saveTimer = globalThis.setTimeout?.(() => { saveTimer = null; persist(); }, 250) ?? null;
    if (!saveTimer) persist();
  };

  // ---- 面板上下文 ------------------------------------------------------
  function makePanelCtx(id, body) {
    const fns = [];
    let disposed = false;
    const ctx = {
      api,
      symbol: { ...symbol },
      setSymbol: (next) => applySymbol({ ...symbol, ...next }),
      navigate: (hash) => appCtx.navigate?.(hash),
      announce: (message) => appCtx.announce?.(message),
      getState: () => ({ ...state, symbol: { ...symbol } }),
      registerCleanup: (fn) => { if (typeof fn === "function") fns.push(fn); },
      refresh: () => remountPanel(id, body),
      get disposed() { return disposed; },
      dispose: () => {
        disposed = true;
        for (const fn of fns.splice(0)) { try { fn(); } catch { /* 单个清理失败不影响其他 */ } }
      },
    };
    return ctx;
  }

  function remountPanel(id, body = null) {
    const spec = getPanel(id);
    const host = grid?.elementFor?.(id) ?? null;
    const target = body ?? grid?.bodyFor?.(id) ?? null;
    if (!spec || !target) return false;
    const prev = cleanups.get(id);
    if (prev) { prev.ctx.dispose(); try { prev.cleanup?.(); } catch { /* 清理异常不阻断重绘 */ } }
    target.replaceChildren();
    const ctx = makePanelCtx(id, target);
    let cleanup = null;
    try {
      cleanup = spec.mount(target, ctx);
    } catch (error) {
      target.replaceChildren(renderErrorBox(`面板渲染失败：${error?.message ?? error}`, { title: spec.title }));
    }
    cleanups.set(id, { ctx, cleanup, host });
    return true;
  }

  function unmountPanel(id) {
    const entry = cleanups.get(id);
    if (!entry) return;
    entry.ctx.dispose();
    try { entry.cleanup?.(); } catch { /* 清理异常不阻断卸载 */ }
    cleanups.delete(id);
  }

  function unmountAll() {
    for (const id of [...cleanups.keys()]) unmountPanel(id);
  }

  // ---- 标的上下文 ------------------------------------------------------
  function applySymbol(next) {
    const name = next.name ?? symbol.name;
    // 不写 `name: undefined`：getSymbol/深链序列化都要求「没有就不出现」
    symbol = { market: String(next.market ?? symbol.market).toUpperCase(), symbol: String(next.symbol ?? symbol.symbol).toUpperCase(), ...(name ? { name } : {}) };
    symbolLabelEl.textContent = `${marketLabel(symbol.market)} ${symbol.symbol}${symbol.name ? ` ${symbol.name}` : ""}`;
    replaceQuery({ market: symbol.market, symbol: symbol.symbol });
    for (const spec of listPanels()) {
      if (spec.requiresSymbol && cleanups.has(spec.id)) remountPanel(spec.id);
    }
  }

  // ---- 动作分发 --------------------------------------------------------
  const applyLayout = (next, { save = true } = {}) => {
    if (!next) return;
    layout = next;
    grid?.update(layout);
    paintChrome();
    if (save) scheduleSave();
  };

  function onAction(action) {
    // 只做「动作 → 新布局」的映射，真正的计算在 kernel/layout.js
    switch (action.type) {
      case "move": applyLayout(movePanel(layout, action.id, action.toIndex)); break;
      case "moveBy": applyLayout(movePanelBy(layout, action.id, action.delta)); break;
      case "resize": applyLayout(resizePanel(layout, action.id, { w: action.w, h: action.h }, getPanel(action.id))); break;
      case "toggleCollapse": applyLayout(toggleCollapse(layout, action.id)); break;
      case "hide": applyLayout(hidePanel(layout, action.id)); break;
      case "show": applyLayout(addPanel(layout, getPanel(action.id))); break;
      case "add": {
        const spec = getPanel(action.id);
        if (!spec) { showNotice(`没有这个面板：${action.id}`, "warn"); return; }
        if (layout.panels.some((panel) => panel.id === spec.id)) showNotice(`面板「${spec.title}」已在布局里`, "info");
        applyLayout(addPanel(layout, spec));
        break;
      }
      case "remove": applyLayout(removePanel(layout, action.id)); break;
      case "preset": {
        const { layout: next, dropped } = applyPreset(layout, action.name, isKnown);
        applyLayout(next, { save: false });
        if (dropped.length) showNotice(`以下面板未注册，已从预设里跳过：${dropped.join("、")}`, "warn");
        saveStore(storage, { ...loadStore(storage, isKnown), active: action.name });
        break;
      }
      default: break;
    }
  }

  // ---- 工具栏 ----------------------------------------------------------
  const presetButtons = () => PRESET_NAMES.map((name) => h("button", {
    type: "button",
    class: `cp-toolbar__preset${layout.name === name ? " is-active" : ""}`,
    "aria-pressed": layout.name === name ? "true" : "false",
    text: name,
    title: `切换到「${name}」预设`,
    onclick: () => onAction({ type: "preset", name }),
  }));

  const savedSelect = h("select", {
    class: "cp-toolbar__select",
    "aria-label": "已保存的布局",
    onchange: (event) => {
      const name = event?.target?.value;
      if (!name) return;
      const saved = store.layouts?.[name];
      if (saved) {
        saveStore(storage, { ...store, active: name });
        applyLayout({ ...saved, name }, { save: false });
        showNotice(`已切换到保存的布局「${name}」`);
      } else {
        onAction({ type: "preset", name });
      }
    },
  });

  const nameInput = h("input", { class: "cp-toolbar__input", type: "text", placeholder: "布局名", "aria-label": "另存为布局名" });
  const symbolInput = h("input", { class: "cp-toolbar__input", type: "text", placeholder: "A:600519", "aria-label": "当前标的" });
  const ioBox = h("textarea", { class: "cp-io", rows: "4", "aria-label": "布局 JSON（导出在此复制，导入在此粘贴）", placeholder: "导出后这里会出现布局 JSON；也可以粘贴一份布局 JSON 再点「导入」" });

  const addMenu = h("details", { class: "cp-menu" },
    h("summary", { class: "cp-toolbar__btn", text: "＋ 添加面板" }),
    h("div", { class: "cp-menu__list" },
      ...groupPanels().map(([group, specs]) => h("div", { class: "cp-menu__group" },
        h("div", { class: "cp-menu__title", text: group }),
        ...specs.map((spec) => h("button", {
          type: "button", class: "cp-menu__item", text: spec.title,
          onclick: () => {
            onAction({ type: "add", id: spec.id });
            // 选完就收起菜单，否则下拉一直压住面板
            if (addMenu.open !== undefined) addMenu.open = false;
            showNotice(`已添加面板「${spec.title}」`);
          },
        }))))));

  const toolbar = h("div", { class: "cp-toolbar card", role: "toolbar", "aria-label": "工作台工具栏" },
    h("div", { class: "cp-toolbar__row" },
      h("strong", { class: "cp-toolbar__brand", text: "工作台" }),
      h("div", { class: "cp-toolbar__presets", role: "group", "aria-label": "布局预设" }, ...presetButtons()),
      savedSelect,
      layoutLabelEl),
    h("div", { class: "cp-toolbar__row" },
      addMenu,
      h("button", { type: "button", class: "cp-toolbar__btn", text: "保存布局", onclick: () => { persist(); showNotice(`已保存布局「${layout.name}」`); } }),
      nameInput,
      h("button", {
        type: "button", class: "cp-toolbar__btn", text: "另存为",
        onclick: () => {
          const name = String(nameInput.value || "").trim();
          if (!name) { showNotice("请先在输入框里写一个布局名", "warn"); return; }
          layout = { ...layout, name };
          persist();
          showNotice(`已另存为「${name}」`);
          paintChrome();
        },
      }),
      h("button", {
        type: "button", class: "cp-toolbar__btn", text: "导出",
        onclick: () => { ioBox.value = exportLayout(layout); showNotice("布局 JSON 已填到下方文本框，可复制保存"); },
      }),
      h("button", {
        type: "button", class: "cp-toolbar__btn", text: "导入",
        onclick: () => {
          const result = importLayout(storage, ioBox.value || "", isKnown);
          if (!result.ok) { showNotice(`导入失败：${result.problems.join("；")}`, "warn"); return; }
          store = result.store ?? loadStore(storage, isKnown);
          applyLayout(result.layout, { save: false });
          if (result.problems.length) showNotice(`导入完成，但有提示：${result.problems.join("；")}`, "warn");
          else showNotice("导入完成");
        },
      }),
      h("button", {
        type: "button", class: "cp-toolbar__btn", text: "恢复默认",
        onclick: () => {
          const reset = resetStore(storage, isKnown);
          store = reset.store;
          applyLayout(reset.layout, { save: false });
          showNotice("已恢复默认布局（盯盘）");
        },
      }),
      symbolInput,
      h("button", {
        type: "button", class: "cp-toolbar__btn", text: "设为当前标的",
        onclick: () => {
          const parsed = parseSymbolText(symbolInput.value);
          if (!parsed) { showNotice("标的格式：A:600519 / US:AAPL", "warn"); return; }
          applySymbol(parsed);
        },
      }),
      symbolLabelEl));

  // ---- 隐藏面板恢复条 ---------------------------------------------------
  function paintChrome() {
    layoutLabelEl.textContent = `${layout.name} · ${summarize(layout).visible}/${summarize(layout).count} 个面板`;
    for (const button of toolbar.querySelectorAll?.(".cp-toolbar__preset") ?? []) {
      const active = String(button.textContent) === layout.name;
      button.setAttribute("aria-pressed", active ? "true" : "false");
      button.className = `cp-toolbar__preset${active ? " is-active" : ""}`;
    }
    const options = [...PRESET_NAMES, ...Object.keys(store.layouts ?? {}).filter((name) => !PRESET_NAMES.includes(name))];
    const seen = new Set();
    savedSelect.replaceChildren(...options.filter((name) => (seen.has(name) ? false : seen.add(name))).map((name) => h("option", {
      value: name, text: store.layouts?.[name] ? `${name}（已保存）` : name,
      ...(layout.name === name ? { selected: "selected" } : {}),
    })));
    const hidden = layout.panels.filter((panel) => panel.hidden);
    hiddenBox.replaceChildren(...(hidden.length
      ? [
        h("span", { class: "cp-hidden__label", text: `隐藏的面板（${hidden.length}）：` }),
        ...hidden.map((panel) => h("button", {
          type: "button", class: "cp-toolbar__btn cp-toolbar__btn--ghost", text: `＋ ${getPanel(panel.id)?.title ?? panel.id}`,
          onclick: () => onAction({ type: "show", id: panel.id }),
        })),
      ]
      : []));
    // node 测试垫片没有 style 对象，退化为内联 style 属性（浏览器两种都认）
    if (hiddenBox.style) hiddenBox.style.display = hidden.length ? "" : "none";
    else hiddenBox.setAttribute("style", hidden.length ? "" : "display:none");
  }

  // ---- 装配 -----------------------------------------------------------
  page.append(toolbar, noticeBox, hiddenBox, gridHost);
  mount.replaceChildren(page);
  symbolLabelEl.textContent = `${marketLabel(symbol.market)} ${symbol.symbol}${symbol.name ? ` ${symbol.name}` : ""}`;

  if (!listPanels().length) {
    gridHost.append(renderEmptyState("没有注册任何面板", "检查 panels/index.js 是否 import 了面板模块"));
  } else {
    grid = createGrid(gridHost, {
      layout,
      onAction,
      mountPanel: (id, body) => remountPanel(id, body),
      unmountPanel: (id) => unmountPanel(id),
    });
  }
  paintChrome();
  if (intent.focus) grid?.focusPanel?.(intent.focus);
  if (notices.length) showNotice(notices.join("；"), "warn");

  // 让「选一只标的」的其它入口（行情表/自选/搜索面板）都能改上下文
  appCtx.registerCleanup?.(() => {
    if (saveTimer) globalThis.clearTimeout?.(saveTimer);
    unmountAll();
    grid?.destroy?.();
    grid = null;
  });

  // 自动化/排障钩子：只读 + 复用同一套 reducer，不额外造一套状态
  globalThis.__cockpit = {
    getLayout: () => JSON.parse(JSON.stringify(layout)),
    getSymbol: () => ({ ...symbol }),
    setSymbol: (next) => applySymbol(next),
    focus: (id) => grid?.focusPanel?.(id),
    action: (action) => onAction(action),
    preset: (name) => onAction({ type: "preset", name }),
    save: () => { persist(); return true; },
    exportJson: () => exportLayout(layout),
    importJson: (text) => { const r = importLayout(storage, text, isKnown); if (r.ok) { store = r.store; applyLayout(r.layout, { save: false }); } return r.ok; },
    reset: () => { const r = resetStore(storage, isKnown); store = r.store; applyLayout(r.layout, { save: false }); return true; },
    drag: (id, point) => grid?.beginDrag?.(id, point) ?? false,
    dragTo: (point) => grid?.dragTo?.(point) ?? null,
    drop: () => grid?.endDrag?.() ?? null,
    resizeTo: (id, point) => { grid?.beginResize?.(id, point); return grid?.resizeTo?.(point) ?? null; },
    dropResize: () => grid?.endResize?.() ?? null,
    panels: () => listPanels().map((spec) => ({ id: spec.id, title: spec.title, kind: spec.kind, group: spec.group })),
    hidden: () => layout.panels.filter((panel) => panel.hidden).map((panel) => panel.id),
    summary: () => summarize(layout),
    symbolKey,
  };

  return { layout, grid };
}

/** 供测试/自动化用：不渲染，只解析意图。 */
export { parseSymbolText };