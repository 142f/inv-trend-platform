/**
 * 运维组面板：调度健康、告警事件。
 * 心跳/事件存储缺失时给可执行的 CLI 命令，而不是显示空表或 0。
 */
import { registerPanel } from "../../kernel/registry.js";
import { h } from "../../../core/dom.js";
import { formatDateTime } from "../../../core/format.js";
import { metricRow, miniTable, panelGaps, sectionTitle, statusPill } from "../shared.js";
import { makeRuntime, unavailableView, levelPill, healthPill } from "./util.js";

const RUN_ONCE_COMMAND = "inv-trend ops run-once --allow-empty";
const EVENTS_WRITE_COMMAND = "inv-trend ops events --write";

function taskEntries(tasks) {
  if (Array.isArray(tasks)) {
    return tasks.map((item) => ({
      name: item?.name ?? item?.task ?? "未知任务",
      status: item?.status ?? "未知",
      lastRun: item?.last_run ?? item?.lastRun ?? null,
      error: item?.error ?? null,
    }));
  }
  if (tasks && typeof tasks === "object") {
    return Object.entries(tasks).map(([name, item]) => ({
      name,
      status: item?.status ?? "未知",
      lastRun: item?.last_run ?? item?.lastRun ?? null,
      error: item?.error ?? null,
    }));
  }
  return [];
}

/* ---------------- ops.health ---------------- */

registerPanel({
  id: "ops.health",
  title: "运维健康",
  group: "运维",
  kind: "native",
  size: { w: 4, h: 3 },
  dataDeps: ["/ops/health"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在读取运维心跳…");
      let payload;
      try {
        payload = await ctx.api.opsHealth({ signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "运维健康加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      const unavailable = payload?.status === "unavailable"
        || payload?.available === false
        || (payload?.healthy === undefined && !payload?.last_run && !payload?.last_ok);

      if (unavailable) {
        rt.render(unavailableView(
          payload?.reason ?? "尚未运行过调度，或心跳文件缺失/不可读。",
          { command: RUN_ONCE_COMMAND, title: "运维状态不可用", gaps: payload?.gaps },
        ));
        return;
      }

      const healthy = payload.healthy;
      const pill = healthPill(healthy, {
        text: payload.status_label ?? (healthy === false ? "异常" : "正常"),
      });
      const tasks = taskEntries(payload.tasks);

      const taskTable = tasks.length
        ? miniTable(tasks, [
            { key: "name", label: "任务", align: "left" },
            {
              key: "status", label: "状态", align: "left",
              render: (row) => {
                const upper = String(row.status).toUpperCase();
                const tone = /FAIL|ERROR|CRITICAL|异常/.test(upper) ? "danger"
                  : /OK|SUCCESS|正常/.test(upper) ? "up" : "warn";
                return statusPill(row.status, tone);
              },
            },
            {
              key: "lastRun", label: "最后运行", align: "right",
              render: (row) => formatDateTime(row.lastRun),
            },
          ], { emptyText: "暂无任务清单", maxRows: 50 })
        : h("p", { class: "cp-sub", text: "任务清单为空（可能是以 --allow-empty 空跑自检）。" });

      rt.render(h("div", { class: "cp-health" },
        h("div", { class: "cp-health__head" },
          pill,
          payload.reason ? h("span", { class: "cp-health__reason", text: String(payload.reason) }) : null),
        metricRow([
          { label: "最后运行", value: formatDateTime(payload.last_run) },
          { label: "最后成功", value: formatDateTime(payload.last_ok) },
          { label: "连续失败", value: payload.consecutive_failures ?? 0 },
        ]),
        sectionTitle("任务清单"),
        taskTable,
        panelGaps(payload.gaps)));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});

/* ---------------- ops.events ---------------- */

registerPanel({
  id: "ops.events",
  title: "告警与事件",
  group: "运维",
  kind: "native",
  size: { w: 8, h: 4 },
  dataDeps: ["/ops/events"],
  mount(container, ctx) {
    const rt = makeRuntime(container, ctx);

    const load = async () => {
      const seq = rt.nextSeq();
      rt.loading("正在读取运维事件…");
      let payload;
      try {
        payload = await ctx.api.opsEvents(50, { signal: rt.signal });
      } catch (error) {
        if (!rt.disposed) rt.error(error, load, "事件加载失败");
        return;
      }
      if (rt.isStale(seq)) return;

      if (payload?.status === "unavailable" || payload?.available === false) {
        rt.render(unavailableView(
          payload.reason ?? "事件存储尚未生成，或事件文件不可读。",
          { command: EVENTS_WRITE_COMMAND, title: "事件不可用", gaps: payload.gaps },
        ));
        return;
      }

      const events = payload.events ?? payload.rows ?? payload.items ?? [];
      if (!events.length) {
        rt.empty("暂无事件", payload.reason ?? "最近 50 条内没有告警或调度事件。");
        return;
      }

      const columns = [
        {
          key: "time", label: "时间", align: "left",
          render: (row) => formatDateTime(row.ts ?? row.time ?? row.created_at ?? row.at),
        },
        {
          key: "level", label: "级别", align: "left",
          render: (row) => levelPill(row.level ?? row.severity),
        },
        {
          key: "type", label: "类型", align: "left",
          render: (row) => row.type ?? row.kind ?? row.event_type ?? "—",
        },
        {
          key: "symbol", label: "标的", align: "left",
          render: (row) => row.symbol ?? row.target ?? row.scope ?? "—",
        },
        {
          key: "summary", label: "摘要", align: "left",
          render: (row) => row.summary ?? row.message ?? row.description ?? row.code ?? "—",
        },
      ];

      rt.render(h("div", { class: "cp-events" },
        miniTable(events, columns, { emptyText: "暂无事件", maxRows: 50 }),
        panelGaps(payload.gaps)));
    };

    void load();
    container.__panel.refresh = load;
    return rt.cleanup;
  },
});
