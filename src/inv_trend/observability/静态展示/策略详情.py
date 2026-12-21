"""Render the strategy-and-signal page; presentation only.

Every number comes from the live snapshot and from the same objects the engine
uses (RegimeThresholds, DEFAULT_CAPS, the decision blocks).  Nothing here
re-derives a threshold, so the page cannot drift from the code it documents.
"""

from __future__ import annotations

from html import escape
from typing import Any, Mapping

from .公共 import render_document, render_meta

_DISCLAIMER = (
    "研究口径页面：说明当前策略如何工作、当前快照里每个信号为什么成立。"
    "不构成投资建议，不连接券商；历史净值未接入，页面不展示收益曲线。"
)

_STATE_ROWS = (
    ("TREND_FRIENDLY", "趋势", "允许", "允许", "1.0", "结构与方向一致，可按满额风险预算下单"),
    ("WEAK_TREND", "弱趋势", "允许", "允许", "0.8", "方向成立但强度不足，按八成预算"),
    ("NEUTRAL", "中性", "0（无方向）", "0（无方向）", "0.5", "证据不足，仅观察"),
    ("RANGE_BOUND", "震荡", "0", "0", "0", "突破系统在震荡市失效，不开仓"),
    ("EXTREME_RISK", "极端风险", "0", "0", "0", "高波动且无方向，硬拦截"),
)


def render_strategy_page(
    payload: Mapping[str, Any],
    meta: dict | None,
    params: Mapping[str, Any],
    *,
    backtest_metrics: Mapping[str, Any] | None = None,
) -> str:
    return render_document(
        _TEMPLATE,
        tab_page="美股前100策略与信号.html",
        placeholders={
            "%META%": render_meta(meta),
            "%DISCLAIMER%": escape(_DISCLAIMER),
            "%MATRIX%": _matrix(params),
            "%PARAMS%": _params(params),
            "%SIGNALS%": _signals(payload),
            "%GATE%": _gate(payload),
            "%PERFORMANCE%": _performance(backtest_metrics),
        },
    )


def _matrix(params: Mapping[str, Any]) -> str:
    rows = "".join(
        "<tr>"
        f"<td><code>{escape(state)}</code> · {escape(label)}</td>"
        f"<td>{escape(long_allowed)}</td><td>{escape(short_allowed)}</td>"
        f"<td class='num'>{escape(scale)}</td><td>{escape(note)}</td>"
        "</tr>"
        for state, label, long_allowed, short_allowed, scale, note in _STATE_ROWS
    )
    gate = params.get("market_gate_rules") or []
    gate_rows = "".join(
        f"<tr><td>{escape(condition)}</td><td>{escape(effect)}</td></tr>"
        for condition, effect in gate
    )
    return (
        "<div class='scroll'><table class='tbl'><thead><tr>"
        "<th scope='col'>个股状态</th><th scope='col'>做多</th><th scope='col'>做空</th>"
        "<th scope='col'>仓位系数</th><th scope='col'>含义</th></tr></thead><tbody>"
        + rows + "</tbody></table></div>"
        "<h3>市场总开关（指数层面）</h3>"
        "<div class='scroll'><table class='tbl'><thead><tr>"
        "<th scope='col'>条件</th><th scope='col'>对个股的作用</th></tr></thead><tbody>"
        + gate_rows + "</tbody></table></div>"
    )


_CAP_ORDER = (
    "max_total_1n_risk_pct",
    "max_direction_1n_risk_pct",
    "max_total_leverage",
    "max_direction_leverage",
)

_CAP_LABELS = {
    "max_total_1n_risk_pct": "总 1N 风险",
    "max_direction_1n_risk_pct": "单方向 1N 风险",
    "max_total_leverage": "总杠杆",
    "max_direction_leverage": "单方向杠杆",
}


def _cap_text(key: str, value: float) -> str:
    if key.endswith("_risk_pct"):
        return f"{value * 100:.4g}%"
    if key.endswith("_leverage"):
        return f"{value:.1f}×"
    return _fmt(value)


def _params(params: Mapping[str, Any]) -> str:
    thresholds = params.get("regime_thresholds") or {}
    raw_caps = params.get("caps") if isinstance(params.get("caps"), Mapping) else {}
    caps = {key: raw_caps[key] for key in _CAP_ORDER if key in raw_caps}
    caps.update({key: value for key, value in raw_caps.items() if key not in caps})
    rows = "".join(
        f"<tr><td>{escape(str(key))}</td><td class='num'>{escape(_fmt(value))}</td></tr>"
        for key, value in thresholds.items()
    )
    cap_rows = "".join(
        "<tr><td>" + escape(_CAP_LABELS.get(key, key)) + "</td><td class='num'>"
        + escape(_cap_text(key, value)) + "</td></tr>"
        for key, value in caps.items()
    )
    decision_rows = "".join(
        f"<tr><td>{escape(str(key))}</td><td class='num'>{escape(_fmt(value))}</td></tr>"
        for key, value in (params.get("decision") or {}).items()
    )
    return (
        "<div class='paramgrid'>"
        "<div><h3>RegimeThresholds</h3><table class='tbl'><tbody>" + rows + "</tbody></table></div>"
        "<div><h3>组合上限 DEFAULT_CAPS</h3><table class='tbl'><tbody>" + cap_rows + "</tbody></table></div>"
        "<div><h3>决策参数</h3><table class='tbl'><tbody>" + decision_rows + "</tbody></table></div>"
        "</div>"
        f"<p class='note'>配置哈希：<code>{escape(str(params.get('config_hash') or '—'))}</code>；"
        f"内容哈希：<code>{escape(str(params.get('content_hash') or '—'))}</code>。"
        "阈值来自代码对象本身，页面不另存一份。</p>"
    )


def _gate(payload: Mapping[str, Any]) -> str:
    gate = ((payload.get("market") or {}).get("market_gate")) or {}
    if not gate:
        return "<p class='note'>本次快照未生成市场总开关（缺少 QQQ/SPY 状态）。</p>"
    return (
        "<dl class='meta gate'>"
        f"<dt>市场状态</dt><dd>{escape(str(gate.get('regime')))}</dd>"
        f"<dt>市场方向</dt><dd>{escape(str(gate.get('direction')))}</dd>"
        f"<dt>允许趋势档</dt><dd>{'是' if gate.get('allow_trend') else '否'}</dd>"
        f"<dt>仓位上限系数</dt><dd>{escape(_fmt(gate.get('cap_scale')))}</dd>"
        f"<dt>证据</dt><dd>{escape('；'.join(gate.get('evidence') or []))}</dd>"
        "</dl>"
    )


_SIGNAL_LIMIT = 40


_PERFORMANCE_UNWIRED = '''<p class="note">未接入。本快照不含净值序列，页面不使用温度分或状态得分冒充收益；
  回测报告在后续版本接入 application/backtest/reporting.py 的产物。</p>'''


def _performance(metrics: Mapping[str, Any] | None) -> str:
    """Real backtest metrics when an artifact exists, otherwise the honest note."""

    if not metrics:
        return _PERFORMANCE_UNWIRED
    rows = "".join(
        "<tr>"
        f"<td>{escape(str(row.get('label')))}</td>"
        f"<td class='num'>{_metric(row.get('value'), str(row.get('unit')))}</td>"
        "</tr>"
        for row in metrics.get("rows") or []
        if isinstance(row, Mapping)
    )
    if not rows:
        return _PERFORMANCE_UNWIRED
    unavailable = "、".join(metrics.get("unavailable") or []) or "无"
    window = metrics.get("window") or {}
    span = ""
    if isinstance(window, Mapping) and (window.get("start") or window.get("end")):
        span = f"，窗口 {escape(str(window.get('start') or '—'))} → {escape(str(window.get('end') or '—'))}"
    return (
        "<div class='scroll'><table class='tbl'><thead><tr><th scope='col'>指标</th><th scope='col'>数值</th></tr></thead><tbody>"
        + rows
        + "</tbody></table></div>"
        + f"<p class='note'>来源：<code>{escape(str(metrics.get('source_path') or '—'))}</code>"
        + f"（策略 {escape(str(metrics.get('strategy_id') or '—'))}{span}）。"
        + f"缺失指标：{escape(unavailable)}。数值由回测制品提供，页面不重算。</p>"
    )


def _metric(value: Any, unit: str) -> str:
    number = _fmt(value)
    if unit == "pct":
        return f"{number}%"
    return number


def _signals(payload: Mapping[str, Any]) -> str:
    ranked = sorted(
        (row for row in payload.get("rows") or [] if isinstance(row, Mapping)),
        key=lambda row: -float(((row.get("decision") or {}).get("rating") or {}).get("score") or 0.0),
    )
    rows = []
    for row in ranked:
        decision = row.get("decision") or {}
        rating = decision.get("rating") or {}
        if rating.get("grade") not in ("A", "B") or len(rows) >= _SIGNAL_LIMIT:
            continue
        votes = decision.get("family_votes") or {}
        vote_text = " ".join(
            f"{name}:{_vote(votes.get(name))}" for name in ("turtle", "sma", "ema", "macd")
        )
        regime = decision.get("regime") or {}
        adjustments = "、".join(rating.get("quality_adjustments") or []) or "无"
        evidence = [escape(str(item)) for item in (regime.get("evidence") or []) if str(item)]
        evidence_html = "<br>".join(evidence) or "—"
        rows.append(
            "<tr>"
            f"<td><b>{escape(str(row.get('symbol')))}</b></td>"
            f"<td>{escape(str(rating.get('grade')))}</td>"
            f"<td>{escape(str(rating.get('direction') or '—'))}</td>"
            f"<td>{escape(str(rating.get('score')))}</td>"
            f"<td>{escape(vote_text)}</td>"
            f"<td>{escape(adjustments)}</td>"
            f"<td>{escape(str(regime.get('regime') or '—'))} / {escape(_fmt(regime.get('confidence')))}</td>"
            f"<td class='evidence'>{evidence_html}</td>"
            "</tr>"
        )
    if not rows:
        return "<p class='empty' role='status'>本次快照没有 A/B 级标的，信号解释区为空。</p>"
    return (
        "<div class='scroll'><table class='tbl signals'><colgroup>"
        "<col style='width:9%'><col style='width:7%'><col style='width:8%'><col style='width:8%'>"
        "<col style='width:16%'><col style='width:14%'><col style='width:14%'><col style='width:24%'>"
        "</colgroup><thead><tr>"
        "<th scope='col'>代码</th><th scope='col'>评级</th><th scope='col'>方向</th><th scope='col'>分数</th>"
        "<th scope='col'>四族投票</th><th scope='col'>质量调整</th><th scope='col'>状态 / 状态得分</th><th scope='col'>状态证据</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        "<p class='note'>按评级分数降序，最多列 40 行（共 "
        + str(sum(1 for r in payload.get("rows") or []
                  if ((r.get("decision") or {}).get("rating") or {}).get("grade") in ("A", "B")))
        + " 个 A/B 级）。投票取值为 long / short / none / conflict；状态得分是启发式分数（0–0.90），"
        "不是胜率。四族共线，票数不等于独立证据数量。</p>"
    )


def _vote(value: Any) -> str:
    return {"long": "多", "short": "空", "conflict": "冲突", "none": "无"}.get(value, str(value or "无"))


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        text = f"{value:.4g}"
        if "e+" in text.lower():
            return f"{value:.4f}".rstrip("0").rstrip(".")
        return text
    return str(value)


_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>美股前100策略与信号</title>
<style>

  h1{font-size:28px; letter-spacing:-.012em; margin:0 0 4px;}
  .sub{color:var(--muted); font-size:14px; margin:0 0 14px;}
  h2{font-size:20px; letter-spacing:-.012em; margin:26px 0 10px; padding-bottom:6px;
    border-bottom:1px solid var(--line);}
  h3{font-size:14px; letter-spacing:.02em; margin:16px 0 6px; color:#3b352c;}
  .paramgrid{display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));
    gap:14px; align-items:start;}
  .paramgrid > div{background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:12px 14px; box-shadow:var(--shadow-card); min-width:0; overflow-x:auto;}
  .tbl{width:100%; border-collapse:separate; border-spacing:0; font-size:13px; margin:8px 0 16px;
    background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden;}
  .tbl th,.tbl td{border-bottom:1px solid #efeae0; padding:8px 12px; text-align:left; vertical-align:top;}
  .tbl thead th{background:#fbf7ef; color:var(--muted); font-size:11px; letter-spacing:.06em; text-transform:uppercase;}
  .tbl tbody tr:nth-child(even) td{background:#fdfaf3;}
  .tbl tr:last-child td{border-bottom:0;}
  .tbl tr:hover td{background:#f6f2e8;}
  .tbl td.num{text-align:right; font-variant-numeric:tabular-nums;}
  .tbl.signals{table-layout:fixed; width:100%;}
  .tbl.signals th,.tbl.signals td{overflow-wrap:anywhere;}
  .tbl.signals td.evidence{white-space:normal;}
  code{font-size:12px; background:#f1ece1; padding:1px 5px; border-radius:5px;}
  .note{color:var(--muted); font-size:13px; line-height:1.6;}
  dl.meta{display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:4px 18px;
    font-size:13px; background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:12px 14px; margin:0 0 8px; box-shadow:var(--shadow-card);}
  dl.meta dt{color:var(--muted); font-size:11px; letter-spacing:.05em; text-transform:uppercase;}
  dl.meta dd{margin:0 0 6px; overflow-wrap:anywhere;}
  dl.gate{grid-template-columns:max-content 1fr; gap:6px 16px;}
  dl.gate dt{align-self:center;}
  dl.gate dd{margin:0;}
  .empty{border:1px dashed #d8d0c0; border-radius:12px; padding:18px; background:#fffdf8;}
  .disclaimer{border-left:3px solid var(--mix);}
  .jump{display:flex; flex-wrap:wrap; gap:6px; margin:0 0 16px;}
  .jump a{font-size:13px; color:var(--accent); text-decoration:none; border:1px solid var(--line);
    background:var(--card); border-radius:999px; padding:4px 12px;}
  .jump a:hover{border-color:var(--accent);}
  .jump a:focus-visible{outline:2px solid var(--accent); outline-offset:2px;}
  .scroll{max-width:100%; overflow-x:auto; margin:8px 0 16px;}
  .scroll .tbl{margin:0;}
  h2[id]{scroll-margin-top:12px;}
</style>
</head>
<body>
<div class="wrap">
  <h1>QQQ+SPY 前100 · 策略与信号</h1>
  <p class="sub">策略怎么判、为什么今天做这几只：状态适配矩阵、生效参数与当前 A/B 级信号的证据链。</p>
  <nav class="jump" aria-label="页内章节">
    <a href="#logic">策略逻辑</a>
    <a href="#matrix">状态矩阵</a>
    <a href="#params">参数</a>
    <a href="#signals">当前信号</a>
    <a href="#performance">历史表现</a>
  </nav>
  <dl class="meta">%META%</dl>
  <p class="disclaimer">%DISCLAIMER%</p>

  <h2 id="logic">一、策略逻辑</h2>
  <p>海龟通道突破（快 20 / 慢 55 双系统）产生方向性触发；方向闸门用收盘价与两条长期均线的关系确认方向，
  并与 DMI 交叉验证；风控对多空使用同一套规则（2N 止损、10/20 日反向通道退出、四项组合上限）。
  多空目前是同一信号的方向镜像，差异只来自状态方向与流动性惩罚。</p>

  <h2 id="matrix">二、状态适配矩阵</h2>
  <p class="note">个股状态由 core/regime.py 判定；市场总开关只能下调、不能上调个股仓位。</p>
  <h3>市场总开关当前值</h3>
  %GATE%
  %MATRIX%
  <p class="note">市场规则：取 QQQ/SPY 两个指数状态中“最弱”的一个（趋势 &gt; 弱趋势 &gt; 中性 &gt; 震荡 &gt; 极端）；
  任一指数极端风险即全市场 0 仓；宽度 &lt; 40% 或宽度样本降级时，趋势档降到弱趋势档。</p>

  <h2 id="params">三、参数与版本</h2>
  %PARAMS%

  <h2 id="signals">四、当前信号解释</h2>
  %SIGNALS%

  <h2 id="performance">五、历史表现</h2>
  %PERFORMANCE%
</div>
</body>
</html>
"""
