/**
 * 面板注册入口：内核只 import 这一个文件。
 *
 * 两个子模块都靠 `registerPanel()` 的副作用注册，因此这里只做 import，
 * 不写任何 id —— 新增/删除面板不需要改本文件之外的内核代码。
 */
import "./native.js";
import "./strategies.js";

export { listPanels, groupPanels, getPanel, panelTitle } from "../kernel/registry.js";