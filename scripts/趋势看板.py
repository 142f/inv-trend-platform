"""本机趋势看板。运行 python scripts/趋势看板.py，--build 仅生成离线页。"""
import json
import re
import sys
import subprocess
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from 趋势异常复盘 import ROOT, indicators

BASE = ROOT / "data" / "snapshots"
CACHE = BASE / "_趋势看板"
PAGE = ROOT / "deliverables" / "趋势交易看板.html"
URL = "http://127.0.0.1:8876/"
SH = ZoneInfo("Asia/Shanghai")
state = b""
template = (ROOT/"frontend"/"趋势交易看板.html").read_text("utf8")


def code(m, s):
    return (("sh" if s.startswith(("6","9")) else "sz") if m=="A" else m.lower()) + s


def fetch(keys):
    result = {}
    for start in range(0,len(keys),50):
        batch = keys[start:start+50]
        try:
            resp = requests.get("https://qt.gtimg.cn/q="+",".join(batch),timeout=5)
            resp.raise_for_status()
        except requests.RequestException:
            continue
        for key, raw in re.findall(r'v_([\w.]+)="([^"]+)"',resp.content.decode("gbk","replace")):
            if key not in batch:
                continue
            f = raw.split("~")
            try:
                stamp = datetime.strptime(re.sub(r"\D","",f[30]),"%Y%m%d%H%M%S")
                bar = dict(date=str(stamp.date()),close=float(f[3]),high=float(f[33]),
                           low=float(f[34]),volume=float(f[6]),open=float(f[5]))
                if 0 < bar["low"] <= bar["close"] <= bar["high"] and bar["volume"]>0:
                    result[key] = bar, str(stamp), float(f[4])
            except (IndexError,ValueError):
                continue
    return result


def read(path):
    return json.loads(path.read_text("utf8"))


def build(live=True):
    now = datetime.now(SH)
    target = str(now.date()-timedelta(days=2))
    folder = max((p for root in (BASE,CACHE) for p in root.glob("20??-??-??")
                  if (p/"run_log.json").exists() and (p/"quotes.json").exists()),
                 key=lambda p: read(p/"meta.json")["generated_at"])
    quotes = read(folder/"quotes.json")["rows"]
    dates = read(folder/"meta.json")["markets"]
    prices = fetch([code(q["market"],q["symbol"]) for q in quotes]) if live else {}
    rows, history = [], []
    for q in quotes:
        m,s = q["market"],q["symbol"]
        path = folder/"kline"/m/(s+".json")
        day = dates[m]["as_of"]
        bars = [b for b in read(path)["bars"] if b["date"]<=day] if path.exists() else []
        source = "日线快照"
        stamp = day
        tick = prices.get(code(m,s))
        if tick and bars:
            bar, ts, previous = tick
            if bar["date"] == bars[-1]["date"] == day:
                stamp,source = ts,"收盘快照"
            elif bar["date"] > bars[-1]["date"] and abs(previous-bars[-1]["close"]) <= max(.01,previous*.002):
                bars.append(bar)
                stamp,day,source = ts,bar["date"],"动态估算"
            elif bar["date"] > bars[-1]["date"]:
                source = "日线待补"
        frame = indicators(bars) if bars else pd.DataFrame()
        if not frame.empty:
            past = frame.loc[frame.index < target].copy()
            past["后续"] = past.收盘.shift(-5)/past.收盘-1
            history.append(past.dropna(subset=["后续"]))
        for mode,dt in [(0,day),(1,target)]:
            data = frame.loc[dt].to_dict() if dt in frame.index else {"判断":"缺少日线"}
            line = frame.loc[:dt,"收盘"].tail(30).tolist() if dt in frame.index else []
            rows.append(dict(模式=mode,市场=m,代码=s,名称=q["name"],时间=dt if mode else stamp,
                             来源="复盘" if mode else source,走势=line,**data))
    stats = []
    if history:
        sample = pd.concat(history)
        for k in ["基础","确认","延续"]:
            r = sample.loc[sample[k]!=0]
            if len(r):
                stats.append(f"{k} {len(r)} 次 · {(r[k]*r.后续>0).mean():.1%}")
    return json.dumps(dict(rows=json.loads(pd.DataFrame(rows).to_json(orient="records")),
        target=target,stats=stats,checked=datetime.now(SH).strftime("%Y-%m-%d %H:%M:%S"),
        fetched=len(prices),snapshot=folder.name),ensure_ascii=False).replace("<",r"\u003c").encode()


def page():
    return template.encode().replace(b"__DATA__",state)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/","/data"):
            return self.send_error(404)
        data = self.path=="/data"
        body = state if data else page()
        self.send_response(200)
        self.send_header("Content-Type",("application/json" if data else "text/html")+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def collect_daily():
    # 收盘后单独生成候选快照，全部标的就绪才切换。
    last = None
    while True:
        now = datetime.now(SH)
        slot = (str(now.date()), now.hour*60+now.minute >= 980)
        if now.hour*60+now.minute >= 375 and last != slot:
            try:
                roots = [p for root in (BASE,CACHE) for p in root.glob("20??-??-??")
                         if (p/"run_log.json").exists()]
                old = max(roots,key=lambda p:read(p/"meta.json")["generated_at"])
                stamp = datetime.fromisoformat(read(old/"meta.json")["generated_at"]).astimezone(SH)
                if stamp.date()==now.date() and stamp.hour*60+stamp.minute >= (980 if slot[1] else 375):
                    last = slot
                    continue
                stage = CACHE/"pending"
                subprocess.run([sys.executable, str(ROOT/"scripts"/"update_market_snapshot.py"),
                                "--out-root",str(stage),"--snapshot-id",slot[0],"--force"],
                               check=True,timeout=1200,stdout=subprocess.DEVNULL)
                candidate = stage/slot[0]
                markets = read(candidate/"meta.json")["markets"]
                def symbols(folder):
                    return {(q["market"],q["symbol"]) for q in read(folder/"quotes.json")["rows"]}
                if not symbols(old).issubset(symbols(candidate)):
                    raise ValueError("部分股票缺失，保留原有日线")
                for m,s in symbols(candidate):
                    bars = read(candidate/"kline"/m/(s+".json"))["bars"]
                    if not bars or bars[-1]["date"] != markets[m]["as_of"] or bars[-1]["date"] < read(old/"meta.json")["markets"][m]["as_of"]:
                        raise ValueError("日线未对齐")
                dest = CACHE/slot[0]
                if dest.exists():
                    dest.rename(CACHE/("prev-"+str(time.time_ns())))
                candidate.rename(dest)
                last = slot
            except Exception as exc:
                print(exc,flush=True)
                time.sleep(1500)
        time.sleep(60)


def update():
    global state
    while True:
        start = time.monotonic()
        try:
            state = build()
            tmp = PAGE.with_suffix(".tmp")
            tmp.write_bytes(page())
            tmp.replace(PAGE)
        except Exception as exc:
            print(exc,flush=True)
        time.sleep(max(2,30-time.monotonic()+start))


if __name__=="__main__":
    PAGE.parent.mkdir(exist_ok=True)
    if "--build" in sys.argv:
        state = build(False)
        PAGE.write_bytes(page())
    else:
        try:
            server = ThreadingHTTPServer(("127.0.0.1",8876),Handler)
        except OSError:
            if "--quiet" not in sys.argv and "rows" in requests.get(URL+"data",timeout=5).json():
                webbrowser.open(URL)
                sys.exit(0)
            raise
        threading.Thread(target=collect_daily,daemon=True).start()
        state = build(False)
        threading.Thread(target=update,daemon=True).start()
        print(URL,flush=True)
        if "--quiet" not in sys.argv:
            webbrowser.open(URL)
        server.serve_forever()
