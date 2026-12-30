"""运行 python scripts/趋势异常复盘.py [快照目录] [复盘日期]。"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def indicators(bars):
    df = pd.DataFrame(bars).set_index("date").sort_index()
    if not df.index.is_unique:
        raise ValueError("重复交易日")
    c, h, l, v = df.close, df.high, df.low, df.volume
    prev = c.shift()
    tr = pd.concat([h-l, (h-prev).abs(), (l-prev).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/14, adjust=False).mean().shift()
    a, b, d = [c.ewm(span=n, adjust=False).mean() for n in (10, 20, 55)]
    top, bottom = h.shift().rolling(20).max(), l.shift().rolling(20).min()
    ratio = v / v.shift().rolling(20).mean().replace(0, float("nan"))
    move = (c-prev)/atr.where(atr > 0)
    trend = ((a>b)&(b>d)).astype(int) - ((a<b)&(b<d)).astype(int)
    ready = c.rolling(55).count().eq(55) & ratio.notna() & move.notna() & (v>0)
    side = (c>top).astype(int) - (c<bottom).astype(int)
    side = side.where(ready, 0)
    strong = (ratio>=1.5) & (side*move>=1) & (side==trend)
    signal = side.where(strong, 0)
    label = trend.map({1:"多头排列",-1:"空头排列",0:"均线交错"})
    label[side==1] = "突破待确认"
    label[side==-1] = "破位待确认"
    label[(ratio>=1.5)&(move.abs()>=1.5)&(side==0)] = "区间放量异动"
    label[signal==1] = "放量突破"
    label[signal==-1] = "放量破位"
    label[~ready] = "数据不足"
    reason = pd.Series("", index=df.index)
    for mask, note in [(ratio<1.5,"量比不足 "), (side*move<1,"同向波幅不足 "), (side!=trend,"均线未配合 ")]:
        reason.loc[mask & side.ne(0)] += note
    reason.loc[signal.ne(0)] = "量价与均线同向"
    reason.loc[side.eq(0)] = "收盘仍在通道内"
    reason.loc[~ready] = "无法判断"
    follow = side.shift().fillna(0).where(ready & (((side.shift()==1)&(c>prev)) | ((side.shift()==-1)&(c<prev))),0)
    return pd.DataFrame(dict(判断=label, 依据=reason, 次日延续=follow.map({1:"向上",-1:"向下",0:"—"}), 收盘=c, 涨跌幅=(c/prev-1)*100, 量比=ratio,
                             变动ATR=move, EMA10=a, EMA20=b, EMA55=d,
                             前20日高=top, 前20日低=bottom, 前日ATR14=atr,
                             基础=side, 确认=signal, 延续=follow))


def generate(folder, target):
    def read(path):
        return json.loads(path.read_text(encoding="utf8"))
    quotes = read(folder/"quotes.json")["rows"]
    dates = read(folder/"meta.json")["markets"]
    rows, history = [], []
    for q in quotes:
        m, s = q["market"], q["symbol"]
        path = folder/"kline"/m/(s+".json")
        bars = read(path)["bars"] if path.exists() else []
        frame = indicators(bars).loc[:dates[m]["as_of"]] if bars else pd.DataFrame()
        for group, day in [("最新", dates[m]["as_of"]), ("前天复盘", target)]:
            values = frame.loc[day].to_dict() if day in frame.index else {"判断":"缺少日线"}
            rows.append(dict(视图=group, 市场=m, 代码=s, 名称=q["name"], 日期=day, **values))
        if not frame.empty:
            past = frame.loc[frame.index < target].copy()
            past["后续"] = past.收盘.shift(-5)/past.收盘-1
            history.append(past.dropna(subset=["后续"]))
    table = pd.DataFrame(rows)
    table["级别"] = table.判断.map({"放量突破":1,"放量破位":1,"区间放量异动":2,
                                  "突破待确认":3,"破位待确认":3}).fillna(4)
    table = table.sort_values(["级别","量比"], ascending=[True,False])
    stats = []
    if history:
        sample = pd.concat(history)
        for key in ["基础","确认","延续"]:
            ret = sample[key]*sample.后续
            hits = ret[sample[key]!=0]
            if len(hits):
                stats.append(f"{key} {len(hits)} 次，方向命中率 {(hits>0).mean():.1%}")
    output = ROOT/"deliverables"/f"趋势异常复盘_{folder.name}_{target}.html"
    output.parent.mkdir(exist_ok=True)
    html = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
    <title>趋势异常复盘</title><style>body{font:15px/1.7 system-ui;background:#f3f6fa;color:#172d42;margin:3%}
    button,input{padding:9px;margin:4px;border:1px solid #abc;border-radius:6px;background:white}
    button{cursor:pointer}button.active{background:#145b62;color:white}section{overflow:auto;max-height:65vh}
    table{border-collapse:collapse;background:white;white-space:nowrap;width:100%;font-variant-numeric:tabular-nums}
    td,th{padding:8px;text-align:right;border-bottom:1px solid #edf1f5}th{position:sticky;top:0;background:#18374c;color:white}
    td:nth-child(3){text-align:left;max-width:210px;overflow:hidden;text-overflow:ellipsis}
    tr.hot{background:#fff0cf}tr:hover{background:#def3ef}</style><h1>趋势异常复盘</h1>"""
    html += f"""<p>本地快照 {folder.name} · {len(quotes)} 只股票 · 各市场按表内日期收盘。前天复盘取 {target}，缺失日线不补值。</p>
    <p>黄色行表示收盘突破前 20 日高点或跌破低点，EMA10、20、55 同向排列，量比 ≥ 1.5，且同向变动 ≥ 1 倍前日 ATR14。
    量比按前 20 日均量计算。区间内放量且绝对变动 ≥ 1.5 ATR 单列观察。涨跌幅单位为 %。</p>
    <details><summary>历史检验 · {' ｜ '.join(stats)}</summary>仅用复盘日前已知的 5 个交易日后收盘方向。基础组为全部通道突破和破位，确认组加均线、量能和波动过滤。延续组要求下一交易日继续同向收盘，从该日收盘起算。样本可能重叠，使用当前股票池，未计成本，不能代表实盘收益。</details>
    <div><button>潜在异常</button><button>最新全部</button><button>前天复盘</button>
    <input placeholder="市场、代码、名称或判断"><b></b></div><section>"""
    for subset in [table[(table.视图=="最新")&(table.级别<=3)],table[table.视图=="最新"],table[table.视图=="前天复盘"]]:
        html += subset.drop(columns=["视图","基础","确认","延续","级别"],errors="ignore").to_html(index=False,na_rep="—",float_format=lambda x:f"{x:.2f}")
        print(len(subset))
        print(subset.loc[subset.级别<=3,["代码","判断","依据","次日延续","量比"]].to_string(index=False)) if len(subset)<100 else print(subset.判断.value_counts())
    html += """</section><script>
    const buttons=[...document.querySelectorAll('button')],input=document.querySelector('input');
    function show(i){buttons.forEach((b,j)=>b.classList.toggle('active',i===j));
    document.querySelectorAll('table').forEach((t,j)=>{t.hidden=i!==j;if(t.hidden)return;
    let n=0;for(const r of t.tBodies[0].rows){r.classList.toggle('hot',/放量突破|放量破位/.test(r.cells[4].textContent));
    r.hidden=!r.textContent.toLowerCase().includes(input.value.trim().toLowerCase());if(!r.hidden)n++}
    document.querySelector('b').textContent=n+' 只';});document.querySelector('section').scrollTop=0}
    buttons.forEach((b,i)=>b.onclick=()=>{input.value='';show(i)});
    input.oninput=()=>show(buttons.findIndex(b=>b.classList.contains('active')));show(0)</script>"""
    output.write_text(html, encoding="utf8")
    print(stats)


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv)>1 else max((ROOT/"data/snapshots").glob("20??-??-??"))
    target = sys.argv[2] if len(sys.argv)>2 else str(date.fromisoformat(folder.name)-timedelta(days=2))
    generate(folder, target)
