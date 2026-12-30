/** 工作台内核测试：布局引擎 / 注册表 / 持久化 / 深链 / 栅格手势。 */
import test from "node:test";
import assert from "node:assert/strict";

import { installDom, createStorage } from "./dom-shim.mjs";

const dom = installDom({ hash: "#/cockpit" });

const layoutMod = await import("../app/cockpit/kernel/layout.js");
const registry = await import("../app/cockpit/kernel/registry.js");
const storage = await import("../app/cockpit/kernel/storage.js");
const deeplink = await import("../app/cockpit/kernel/deeplink.js");
const { createGrid } = await import("../app/cockpit/kernel/grid.js");
const contract = await import("../app/cockpit/contract.js");

const fakeSpec = (id, extra = {}) => ({
  id, title: `面板 ${id}`, group: "行情", size: { w: 6, h: 3 },
  mount: () => () => {}, ...extra,
});

function seedRegistry(ids = ["p.a", "p.b", "p.c"]) {
  registry.__resetRegistry();
  for (const id of ids) registry.registerPanel(fakeSpec(id));
}

// ---------------------------------------------------------------- 布局引擎
test("layout: 规范化会把越界尺寸夹回合法区间", () => {
  const layout = layoutMod.createLayout("t", [
    { id: "a", w: 99, h: 0 },
    { id: "b", w: 0, h: 30 },
  ]);
  assert.deepEqual(layout.panels.map((p) => [p.id, p.w, p.h]), [["a", 12, 2], ["b", 3, 24]]);
  const spec = { minSize: { w: 6, h: 4 } };
  const clamped = layoutMod.normalizePanel({ id: "c", w: 1, h: 1 }, spec);
  assert.deepEqual([clamped.w, clamped.h], [6, 4]);
});

test("layout: 拖拽换位 / 位移 / 越界夹紧 都是纯函数且幂等", () => {
  const base = layoutMod.createLayout("t", [{ id: "a" }, { id: "b" }, { id: "c" }]);
  const moved = layoutMod.movePanel(base, "c", 0);
  assert.deepEqual(moved.panels.map((p) => p.id), ["c", "a", "b"]);
  assert.deepEqual(base.panels.map((p) => p.id), ["a", "b", "c"], "不得原地修改入参");
  assert.deepEqual(layoutMod.movePanel(base, "a", 99).panels.map((p) => p.id), ["b", "c", "a"]);
  assert.equal(layoutMod.movePanel(base, "nope", 0), base, "未知 id 原样返回");
  assert.deepEqual(layoutMod.movePanelBy(base, "a", 2).panels.map((p) => p.id), ["b", "c", "a"]);
});

test("layout: 缩放受 minSize/maxSize 约束，非法输入不产生半坏状态", () => {
  seedRegistry();
  const base = layoutMod.createLayout("t", [{ id: "p.a", w: 6, h: 3 }]);
  const spec = { minSize: { w: 4, h: 2 }, maxSize: { w: 8, h: 6 } };
  assert.deepEqual(pick(layoutMod.resizePanel(base, "p.a", { w: 9, h: 9 }, spec).panels[0]), [8, 6]);
  assert.deepEqual(pick(layoutMod.resizePanel(base, "p.a", { w: 1, h: 1 }, spec).panels[0]), [4, 2]);
  assert.equal(layoutMod.resizePanel(base, "p.a", null, spec), base);
  assert.equal(layoutMod.resizePanel(base, "p.a", { w: 6, h: 3 }, spec), base, "尺寸未变化时返回同一对象");
});

test("layout: 折叠 / 隐藏 / 添加 / 删除", () => {
  seedRegistry();
  const base = layoutMod.createLayout("t", [{ id: "p.a" }]);
  assert.equal(layoutMod.toggleCollapse(base, "p.a").panels[0].collapsed, true);
  assert.equal(layoutMod.toggleCollapse(layoutMod.toggleCollapse(base, "p.a"), "p.a").panels[0].collapsed, undefined);
  const hidden = layoutMod.hidePanel(base, "p.a");
  assert.equal(layoutMod.visiblePanels(hidden).length, 0);
  assert.equal(layoutMod.summarize(hidden).hidden, 1);
  const shown = layoutMod.addPanel(hidden, registry.getPanel("p.a"));
  assert.equal(shown.panels.length, 1, "重复添加不产生第二个面板");
  assert.equal(shown.panels[0].hidden, undefined, "重复添加等价于取消隐藏");
  assert.equal(layoutMod.addPanel(base, registry.getPanel("p.b")).panels.length, 2);
  assert.equal(layoutMod.removePanel(base, "p.a").panels.length, 0);
  assert.equal(layoutMod.removePanel(base, "nope").panels.length, 1);
});

test("layout: 预设会跳过未注册面板并如实报告 dropped", () => {
  seedRegistry(["cockpit.summary", "market.quotes"]);
  const { layout, dropped } = layoutMod.layoutFromPreset("盯盘", (id) => registry.hasPanel(id));
  assert.deepEqual(layout.panels.map((p) => p.id), ["cockpit.summary", "market.quotes"]);
  assert.ok(dropped.includes("symbol.kline"));
  assert.ok(dropped.every((id) => !registry.hasPanel(id)));
});

test("layout: 反序列化逐项修复，坏输入只报问题不抛错", () => {
  seedRegistry();
  const ok = layoutMod.deserialize(JSON.stringify({ version: 1, name: "x", panels: [{ id: "p.a", w: 4, h: 2 }, "p.b"] }),
    (id) => registry.hasPanel(id));
  assert.deepEqual(ok.layout.panels.map((p) => [p.id, p.w, p.h]), [["p.a", 4, 2], ["p.b", 6, 3]]);
  const bad = layoutMod.deserialize("{oops");
  assert.equal(bad.layout, null);
  assert.match(bad.problems[0], /JSON/);
  const unknown = layoutMod.deserialize({ version: 1, panels: [{ id: "ghost" }] }, (id) => registry.hasPanel(id));
  assert.equal(unknown.layout, null);
  assert.ok(unknown.problems.some((item) => item.includes("未注册")));
  const dup = layoutMod.deserialize({ version: 1, panels: [{ id: "p.a" }, { id: "p.a" }] }, () => true);
  assert.equal(dup.layout.panels.length, 1);
  assert.ok(dup.problems.some((item) => item.includes("重复")));
  const future = layoutMod.deserialize({ version: 99, panels: [{ id: "p.a" }] }, () => true);
  assert.ok(future.problems.some((item) => item.includes("版本")));
});

const pick = (panel) => [panel.w, panel.h];

// ---------------------------------------------------------------- 注册表
test("registry: 校验会拦住坏规格与重复 id", () => {
  registry.__resetRegistry();
  assert.throws(() => registry.registerPanel({ id: "x", group: "行情", mount: () => {} }), /title/);
  assert.throws(() => registry.registerPanel({ id: "x", title: "x", group: "不存在", mount: () => {} }), /group/);
  assert.throws(() => registry.registerPanel({ id: "x", title: "x", group: "行情" }), /mount/);
  assert.throws(() => registry.registerPanel({ id: "x", title: "x", group: "行情", mount: () => {}, size: { w: 0, h: 3 } }), /size/);
  registry.registerPanel(fakeSpec("x"));
  assert.throws(() => registry.registerPanel(fakeSpec("x")), /重复/);
  assert.equal(registry.getPanel("x").kind, "native", "kind 有默认值");
  assert.equal(registry.panelTitle("x"), "面板 x");
});

test("registry: 分组与按 kind 过滤", () => {
  registry.__resetRegistry();
  registry.registerPanel(fakeSpec("a", { group: "行情" }));
  registry.registerPanel(fakeSpec("b", { group: "策略", kind: "strategy" }));
  assert.deepEqual(registry.listPanels({ kind: "strategy" }).map((s) => s.id), ["b"]);
  assert.deepEqual(registry.groupPanels().map(([group, items]) => [group, items.length]), [["行情", 1], ["策略", 1]]);
});

// ---------------------------------------------------------------- 持久化
test("storage: 保存 → 读取 → 覆盖 → 删除 全链路", () => {
  seedRegistry();
  const store = createStorage();
  const layout = layoutMod.createLayout("我的盯盘", [{ id: "p.a", w: 8, h: 4 }]);
  const saved = storage.saveLayout(store, layout);
  assert.equal(saved.ok, true);
  const loaded = storage.loadStore(store, (id) => registry.hasPanel(id));
  assert.deepEqual(loaded.layouts["我的盯盘"].panels.map((p) => [p.id, p.w, p.h]), [["p.a", 8, 4]]);
  assert.equal(loaded.active, "我的盯盘");
  const patched = storage.saveLayout(store, layoutMod.createLayout("我的盯盘", [{ id: "p.a", w: 12, h: 3 }]));
  assert.equal(patched.ok, true);
  assert.equal(storage.loadStore(store, () => true).layouts["我的盯盘"].panels[0].w, 12);
  const deleted = storage.deleteLayout(store, "我的盯盘");
  assert.equal(deleted.ok, true);
  assert.equal(storage.loadStore(store, () => true).layouts["我的盯盘"], undefined);
});

test("storage: 坏 JSON / 未知面板 / 无 localStorage 都降级不崩", () => {
  seedRegistry();
  const broken = createStorage({ [contract.STORAGE_KEY]: "{not json" });
  const loaded = storage.loadStore(broken, (id) => registry.hasPanel(id));
  assert.equal(loaded.active, "盯盘");
  assert.match(loaded.problems.join(), /损坏/);
  assert.equal(storage.loadStore(null, () => true).problems.length, 1);
  const ghost = createStorage({ [contract.STORAGE_KEY]: JSON.stringify({ active: "x", layouts: { x: { version: 1, panels: [{ id: "ghost" }] } } }) });
  const ghostStore = storage.loadStore(ghost, (id) => registry.hasPanel(id));
  assert.equal(ghostStore.layouts.x, undefined);
  assert.match(ghostStore.problems.join(), /不可用/);
});

test("storage: 导入单份 / 导入集合 / 非法文本", () => {
  seedRegistry();
  const store = createStorage();
  const text = storage.exportLayout(layoutMod.createLayout("导入布局", [{ id: "p.a", w: 6, h: 2 }]));
  const single = storage.importLayout(store, text, (id) => registry.hasPanel(id));
  assert.equal(single.ok, true);
  assert.equal(single.layout.name, "导入布局");
  assert.equal(storage.loadStore(store, () => true).active, "导入布局");

  const bundle = storage.exportStore({ active: "A", layouts: { A: layoutMod.createLayout("A", [{ id: "p.a" }]), B: layoutMod.createLayout("B", [{ id: "p.b" }]) } });
  const multi = storage.importLayout(store, bundle, (id) => registry.hasPanel(id));
  assert.equal(multi.ok, true);
  assert.deepEqual(Object.keys(multi.store.layouts).sort(), ["A", "B", "导入布局"]);

  const bad = storage.importLayout(store, "不是 JSON", () => true);
  assert.equal(bad.ok, false);
  assert.match(bad.problems[0], /JSON/);
});

test("storage: 恢复默认清掉本地集合且给回盯盘预设", () => {
  seedRegistry();
  const store = createStorage({ [contract.STORAGE_KEY]: JSON.stringify({ active: "自定义", layouts: { 自定义: { version: 1, panels: [{ id: "p.a" }] } } }) });
  const reset = storage.resetStore(store, (id) => registry.hasPanel(id));
  assert.equal(reset.store.active, "盯盘");
  assert.equal(reset.layout.name, "盯盘");
  assert.equal(store.getItem(contract.STORAGE_KEY), null);
});

// ---------------------------------------------------------------- 深链
test("deeplink: 合法参数解析 / 非法预设与面板只提示不崩", () => {
  seedRegistry();
  const ok = deeplink.resolveCockpitIntent({ layout: "持仓", focus: "p.a", market: "us", symbol: "aapl" }, (id) => registry.hasPanel(id));
  assert.deepEqual([ok.layoutName, ok.focus, ok.market, ok.symbol, ok.problems.length], ["持仓", "p.a", "US", "aapl", 0]);
  const bad = deeplink.resolveCockpitIntent({ layout: "没有这个", focus: "ghost" }, (id) => registry.hasPanel(id));
  assert.equal(bad.layoutName, null);
  assert.equal(bad.focus, null);
  assert.equal(bad.problems.length, 2);
});

test("deeplink: 旧路由有等价工作台深链", () => {
  assert.deepEqual(deeplink.legacyIntent("kline", { market: "us", symbol: "AAPL" }),
    { layoutName: "复盘", focus: "symbol.kline", market: "US", symbol: "AAPL" });
  assert.deepEqual(deeplink.legacyIntent("watchlist").focus, "market.watchlist");
  assert.equal(deeplink.legacyIntent("nope"), null);
  assert.equal(deeplink.buildCockpitHash({ layout: "盯盘", focus: "market.quotes", market: "A", symbol: "600519" }),
    "#/cockpit?layout=%E7%9B%AF%E7%9B%98&focus=market.quotes&market=A&symbol=600519");
});

test("deeplink: focus 指向隐藏/缺失面板时会自动恢复", () => {
  seedRegistry();
  const hidden = layoutMod.hidePanel(layoutMod.createLayout("t", [{ id: "p.a" }]), "p.a");
  const restored = deeplink.focusPanelInLayout(hidden, "p.a", { get: registry.getPanel }, (id) => registry.hasPanel(id));
  assert.equal(restored.panels[0].hidden, undefined);
  const added = deeplink.focusPanelInLayout(layoutMod.createLayout("t", [{ id: "p.a" }]), "p.b", { get: registry.getPanel }, (id) => registry.hasPanel(id));
  assert.deepEqual(added.panels.map((p) => p.id), ["p.a", "p.b"]);
  const ghost = deeplink.focusPanelInLayout(layoutMod.createLayout("t", [{ id: "p.a" }]), "ghost", { get: registry.getPanel }, () => false);
  assert.deepEqual(ghost.panels.map((p) => p.id), ["p.a"]);
});

// ---------------------------------------------------------------- 栅格手势
function makeGrid(ids = ["p.a", "p.b", "p.c"], customRects = null) {
  seedRegistry(ids);
  const actions = [];
  const mounted = [];
  const unmounted = [];
  const layout = layoutMod.createLayout("t", ids.map((id) => ({ id, w: 6, h: 3 })));
  const host = dom.createElement("div");
  // 每个面板 400×132 像素，纵向排布：拖到第二块右下方 = 插到第 2 位之后
  const rects = customRects ?? new Map(ids.map((id, index) => [id, { left: 0, top: index * 140, width: 400, height: 132 }]));
  const grid = createGrid(host, {
    layout,
    onAction: (action) => actions.push(action),
    mountPanel: (id) => mounted.push(id),
    unmountPanel: (id) => unmounted.push(id),
    measure: (node) => {
      const id = node?.getAttribute?.("data-panel-id");
      if (id && rects.has(id)) return rects.get(id);
      if (node === host || node?.className === "cp-grid") return { left: 0, top: 0, width: 1200, height: 400 };
      return { left: 0, top: 0, width: 400, height: 132 };
    },
  });
  return { grid, host, actions, mounted, unmounted, rects };
}

test("grid: 首屏按布局挂载全部可见面板，隐藏面板不挂", () => {
  const { grid, host, mounted } = makeGrid();
  assert.deepEqual(mounted, ["p.a", "p.b", "p.c"]);
  assert.equal(host.children[0].children.length, 3);
  grid.update(layoutMod.hidePanel(grid.getLayout(), "p.b"));
  assert.deepEqual(mounted, ["p.a", "p.b", "p.c"], "隐藏不重新挂载其它面板");
  assert.equal(grid.bodyFor("p.b"), null);
  grid.destroy();
});

test("grid: 拖拽把面板移到目标位置并发 move 动作", () => {
  const { grid, actions } = makeGrid();
  assert.equal(grid.beginDrag("p.a", { x: 10, y: 10 }), true);
  const index = grid.dragTo({ x: 200, y: 500 }); // 拖到最下面 → 插到末尾
  assert.equal(index, 3);
  grid.endDrag();
  assert.deepEqual(actions.at(-1), { type: "move", id: "p.a", toIndex: 3 });
  assert.equal(grid.beginDrag("ghost", { x: 0, y: 0 }), false, "未挂载的面板不能拖");
  grid.destroy();
});

test("grid: 真实指针事件（标题按下 → 移动 → 松开）能换位，不依赖自动化钩子", () => {
  // 回归：attachDrag 曾裸调用 beginDrag（未加 api. 前缀），浏览器里是 ReferenceError，
  // 而钩子测试全绿 —— 这条用例从 DOM 事件入口走一遍真实链路。
  const { grid, actions } = makeGrid();
  const host = grid.elementFor("p.a");
  const head = (host.children ?? []).find((node) => String(node.className ?? "").includes("cp-panel__head"));
  assert.ok(head, "面板头节点存在");
  head.dispatch("mousedown", { button: 0, clientX: 10, clientY: 10, target: { tagName: "SPAN" } });
  document.dispatch("mousemove", { clientX: 200, clientY: 500 });
  assert.match(String(grid.elementFor("p.a").className), /is-dragging/, "拖动中的面板要保留 is-dragging 视觉反馈");
  document.dispatch("mouseup", {});
  assert.deepEqual(actions.at(-1), { type: "move", id: "p.a", toIndex: 3 }, "真实指针链路也要发 move 动作");
  grid.destroy();
  document.dispatch("mousemove", { clientX: 200, clientY: 500 });
  document.dispatch("mouseup", {});
  assert.deepEqual(actions.at(-1), { type: "move", id: "p.a", toIndex: 3 }, "destroy 后文档监听已移除，不再产生动作");
});

test("grid: 落点按「第一个中线低于指针的面板」算，不被最近中心带偏", () => {
  // 回归：旧实现取「距离最近的面板中心」，遇到一高一矮相邻面板时，
  // 在矮面板上半区松手会插到矮面板之后（用户看到的是插到它前面）。
  const rects = new Map([
    ["p.a", { left: 0, top: 0, width: 400, height: 600 }],   // 高的，中心 y=300
    ["p.b", { left: 0, top: 610, width: 400, height: 60 }],  // 矮的，中心 y=640
    ["p.c", { left: 0, top: 680, width: 400, height: 60 }],  // 中心 y=710
  ]);
  const { grid, actions } = makeGrid(["p.a", "p.b", "p.c"], rects);
  grid.beginDrag("p.a", { x: 10, y: 10 });
  assert.equal(grid.dragTo({ x: 100, y: 620 }), 1, "矮面板上半区松手 → 插到它前面");
  assert.equal(grid.dragTo({ x: 100, y: 700 }), 2, "矮面板下半区松手 → 插到它后面");
  assert.equal(grid.dragTo({ x: 100, y: 2000 }), 3, "拖到最下面 → 末尾");
  grid.endDrag();
  assert.equal(actions.at(-1).toIndex, 3);
  grid.destroy();
});
test("grid: 缩放按 44px 行高与 12 列折算并发 resize 动作", () => {
  const { grid, actions } = makeGrid();
  assert.equal(grid.beginResize("p.a", { x: 0, y: 0 }), true);
  const size = grid.resizeTo({ x: 200, y: 88 }); // +2 列、+2 行
  assert.deepEqual(size, { w: 8, h: 5 });
  grid.endResize();
  assert.deepEqual(actions.at(-1), { type: "resize", id: "p.a", w: 8, h: 5 });
  grid.destroy();
});

test("grid: 折叠后标题栏按钮改成「展开」，再点回去变「折叠」", () => {
  // 回归：标题栏只在 buildPanel 时生成，状态变了不重画 → 折叠后按钮文案仍是「折叠面板」，
  // 用户以为点了没反应。
  const { grid } = makeGrid();
  const headOf = (id) => grid.elementFor(id).children.find((node) => String(node.className ?? "").includes("cp-panel__head"));
  // 按钮放在 actions 里，得递归找
  const walk = (node, hit = []) => {
    for (const child of node?.children ?? []) { hit.push(child); walk(child, hit); }
    return hit;
  };
  const collapseBtn = (id) => walk(headOf(id)).find((node) => String(node.className ?? "").includes("cp-panel__btn")
    && String(node.getAttribute?.("title") ?? "").includes("面板"));
  assert.equal(collapseBtn("p.a").getAttribute("title"), "折叠面板");
  collapseBtn("p.a").click();
  grid.update(layoutMod.toggleCollapse(grid.getLayout(), "p.a"));
  assert.match(String(grid.elementFor("p.a").className), /is-collapsed/);
  assert.equal(collapseBtn("p.a").getAttribute("title"), "展开面板", "折叠后应提示可展开");
  assert.equal(collapseBtn("p.a").textContent, "▸");
  collapseBtn("p.a").click();
  grid.update(layoutMod.toggleCollapse(grid.getLayout(), "p.a"));
  assert.equal(collapseBtn("p.a").getAttribute("title"), "折叠面板");
  assert.equal(collapseBtn("p.a").textContent, "▾");
  grid.destroy();
});

test("grid: 折叠/隐藏按钮走同一套动作，缺注册面板显示提示而非白屏", () => {
  const { grid, actions, host } = makeGrid();
  const missing = layoutMod.addPanel(grid.getLayout(), { id: "ghost.panel", size: { w: 4, h: 2 } });
  grid.update(missing);
  const ghostNode = host.children[0].children.find((node) => node.getAttribute("data-panel-id") === "ghost.panel");
  assert.ok(ghostNode, "未注册面板也要渲染成占位块");
  assert.match(ghostNode.textContent, /未注册/);
  const firstPanel = host.children[0].children.find((node) => node.getAttribute("data-panel-id") === "p.a");
  const collapseBtn = firstPanel.findAll((node) => String(node.getAttribute?.("aria-label") ?? "").includes("折叠"))[0];
  assert.ok(collapseBtn, "面板标题栏必须有折叠按钮");
  collapseBtn.click();
  assert.deepEqual(actions.at(-1), { type: "toggleCollapse", id: "p.a" });
  grid.destroy();
});

test("grid: destroy 卸载全部面板并移除监听", () => {
  const { grid, unmounted, host } = makeGrid();
  grid.destroy();
  assert.deepEqual(unmounted.sort(), ["p.a", "p.b", "p.c"]);
  assert.equal(host.children.length, 0);
});

test("contract: 预设引用的面板 id 都在标题表里，避免出现无名面板", () => {
  for (const [name, panels] of Object.entries(contract.PRESETS)) {
    assert.ok(panels.length > 0, `${name} 预设不能为空`);
    for (const panel of panels) {
      assert.ok(contract.PANEL_TITLES[panel.id], `${name} 预设里的 ${panel.id} 缺标题`);
      assert.ok(panel.w >= 1 && panel.w <= 12, `${panel.id} 宽度越界`);
      assert.ok(panel.h >= 1, `${panel.id} 高度越界`);
    }
    const ids = panels.map((panel) => panel.id);
    assert.equal(new Set(ids).size, ids.length, `${name} 预设里有重复面板`);
  }
});