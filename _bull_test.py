import json, urllib.request
UA={'User-Agent':'Mozilla/5.0'}
def get(url):
    req=urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())
rows={}
for a,b in [(1990,1999),(2000,2009),(2010,2019),(2020,2026)]:
    url=f'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000001,month,{a}-01-01,{b}-12-31,200,qfq'
    for item in get(url)['data']['sh000001']['month']:
        rows[item[0]]=float(item[2])
series=sorted(rows.items())
dates=[d for d,_ in series]
px=[c for _,c in series]
def ma(i, n):
    if i+1<n: return None
    return sum(px[i-n+1:i+1])/n
def fwd(i,h):
    return None if i+h>=len(px) else px[i+h]/px[i]-1
def dd(i, n):
    window=px[max(0,i-n+1):i+1]
    return px[i]/max(window)-1
rec=[]
for i in range(60, len(px)):
    m60=ma(i,60); m12=ma(i,12)
    draw=dd(i,36)
    if m60 is None: continue
    if px[i]>=m60 and px[i]>=m12: regime='牛'
    elif px[i]<m60 and px[i]<m12: regime='熊'
    else: regime='震荡'
    if draw>=-0.10: depth='近高点'
    elif draw<=-0.25: depth='深回撤'
    else: depth='中回撤'
    rec.append((dates[i], px[i], regime, depth, round(draw*100,1), fwd(i,12), fwd(i,36)))
def show(title, key, order):
    print('\n==', title, '==')
    for horizon, idx in (('12m',5),('36m',6)):
        pool=[r for r in rec if r[idx] is not None]
        base=sum(r[idx] for r in pool)/len(pool)
        print(horizon, 'base', round(base*100,1), 'n', len(pool))
        groups={k:[] for k in order}
        for r in pool: groups[r[key]].append(r[idx])
        for g in order:
            xs=groups[g]
            if not xs: continue
            print(f'  {g} n={len(xs):4} mean={sum(xs)/len(xs)*100:6.1f}% hit={sum(v>0 for v in xs)/len(xs)*100:4.0f}%')
        sparse=pool[::12]
        groups={k:[] for k in order}
        for r in sparse: groups[r[key]].append(r[idx])
        print('  每年1次', len(sparse))
        for g in order:
            xs=groups[g]
            if not xs: continue
            print(f'    {g} n={len(xs):3} mean={sum(xs)/len(xs)*100:6.1f}% hit={sum(v>0 for v in xs)/len(xs)*100:4.0f}%')
show('月线相对12月与60月均线', 2, ('牛','震荡','熊'))
show('距36个月高点', 3, ('近高点','中回撤','深回撤'))
last=rec[-1]
print('\nNOW', last[0], round(last[1],2), last[2], last[3], 'dd36', last[4])
m60=sum(px[-60:])/60
m12=sum(px[-12:])/12
print('MA12', round(m12,1), 'MA60', round(m60,1), 'vsMA60', round((px[-1]/m60-1)*100,1))