#!/usr/bin/env python3
"""Append-only local forecast journal and Binance spot replay. All timestamps Beijing."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen

HOME = Path.home() / '.local/share/btc-outlook'
LOG = HOME / 'history.jsonl'
PAGE = HOME / '历史预判.md'
BJ = timezone(timedelta(hours=8))
DEFAULT = 'Binance BTCUSDT spot'
API = 'https://api.binance.com/api/v3/klines'
MIN = 60_000


def now():
    return datetime.now(BJ).replace(microsecond=0)


def local(s):
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=BJ) if not d.tzinfo else d.astimezone(BJ)


def fmt(d):
    return d.isoformat(' ', timespec='seconds')


def ms(d):
    return int(d.timestamp()) * 1000


def show(t):
    return datetime.fromtimestamp(t/1000, BJ).strftime('%m-%d %H:%M')


def positive(v):
    return type(v) in (float, int) and math.isfinite(v) and v > 0


def bounds(z):
    if positive(z):
        return z, z
    if isinstance(z,list) and len(z)==2 and all(map(positive,z)) and z[0]<=z[1]:
        return z
    raise ValueError('价位应为正数或 [下限,上限]')


def draft(data, at, imported=False):
    for k in ('summary','invalid','market'):
        if not str(data.get(k,DEFAULT if k=='market' else '') or '').strip():
            raise ValueError('缺少 '+k)
    if not positive(data.get('price')) and data.get('price') is not None:
        raise ValueError('无可靠价格时使用 null')
    if data.get('direction') not in ('涨','跌','区间','未指定'):
        raise ValueError('direction 须为涨、跌、区间或未指定')
    if data['direction']=='区间':
        bounds(data['range'])
    if not isinstance(data.get('path',[]),list):
        raise ValueError('path 应为列表')
    for z in data.get('path',[]):
        bounds(z)
    if not all(positive(n) for n in data.get('levels',[])):
        raise ValueError('levels 应为正数列表')
    data = {k:data[k] for k in ('price','direction','range','summary','path','levels',
                                 'invalid','alternatives','basis','market','source','quote_at') if k in data}
    data.setdefault('market',DEFAULT)
    return dict(type='forecast',at=fmt(at),imported=imported,**data)


def forecast(data, imported=False):
    at = local(data['at']) if imported else now()
    if at>now():
        raise ValueError('不能补录未来记录')
    end = local(data['end']) if data.get('end') else at+timedelta(hours=float(data.get('hours',24)))
    if end<=at:
        raise ValueError('截止时间必须晚于预判')
    return dict(draft(data,at,imported),end=fmt(end))


def view(events):
    forecasts = sorted((e for e in events if e['type']=='forecast'),key=lambda e:(e['at'],e['id']))
    last = {e['ref']:e for e in events if e['type']=='review'}
    return forecasts,last


def render(events):
    fs,notes = view(events)
    lines = ['# BTC 历史预判与复盘','', '北京时间 · 新记录在前 · 复盘按调用时更新。补录时间取当时的行情快照，未明确的期限仅作观察参考。','']
    for f in reversed(fs):
        key = f['id']
        lines += [f"## {key}　{f['at'][:16]}"+('（补录）' if f['imported'] else ''),'',
                  f"{f['market']} · 参考价 {f.get('price') or '暂无'} · 截止 {f['end'][:16]} · 期末方向 {f['direction']} {f.get('range','')}",'',
                  f"**主判断**　{f['summary']}",'',f"**失效条件**　{f['invalid']}",'']
        for k,label in [('basis','依据'),('alternatives','其他情景')]:
            if f.get(k):
                lines += [f"**{label}**　{f[k]}",'']
        if key in notes:
            n=notes[key]
            lines += [f"**{n['status']} · {n['at'][:16]}**　{n['text']}",'']
        else:
            lines += ['尚未复盘。','']
    tmp=PAGE.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines),encoding='utf8')
    tmp.replace(PAGE)


def journal(entry=None):
    if entry is None and not LOG.exists():
        return []
    HOME.mkdir(parents=True, mode=0o700,exist_ok=True)
    with LOG.open('a+',encoding='utf8') as fp:
        fcntl.flock(fp,fcntl.LOCK_EX)
        fp.seek(0)
        events=[json.loads(line) for line in fp if line.strip()]
        if entry is None:
            return events
        fs,notes=view(events)
        if entry['type']=='forecast':
            # Repeating the same submission immediately must not double-count it.
            for prev in reversed(fs):
                if abs((local(prev['at'])-local(entry['at'])).total_seconds())>90:
                    continue
                cleaned=lambda e:{k:v for k,v in e.items() if k not in ('at','id','end')}
                if (cleaned(prev)==cleaned(entry) and
                    local(prev['end'])-local(prev['at'])==local(entry['end'])-local(entry['at'])):
                    render(events)
                    return prev
            entry['id']=f'BTC-{len(fs)+1:05d}'
        else:
            f=next((r for r in fs if r['id']==entry['ref']),None)
            if not f:
                raise ValueError('找不到预判编号')
            if entry['status']=='到期复盘' and now()<local(f['end']):
                raise ValueError('尚未到期，请记为阶段复盘')
            if notes.get(f['id'],{}).get('status')=='到期复盘' and entry['status']=='阶段复盘':
                raise ValueError('不能退回阶段状态')
            if all(notes.get(f['id'],{}).get(k)==entry[k] for k in ('status','text')):
                return notes[f['id']]
        fp.write(json.dumps(entry,ensure_ascii=False,allow_nan=False)+'\n')
        fp.flush()
        os.fsync(fp.fileno())
        render(events+[entry])
        return entry


def minutes(start,stop):
    while start<stop:
        limit=min(1000,(stop-start)//MIN)
        url=API+'?'+urlencode(dict(symbol='BTCUSDT',interval='1m',startTime=start,
                                   endTime=stop-1,limit=limit))
        with urlopen(url,timeout=12) as response:
            records=json.load(response)
        if not isinstance(records,list) or len(records)!=limit:
            raise ValueError('分钟线数量不完整')
        for row in records:
            if row[0]!=start or row[6]!=start+MIN-1:
                raise ValueError('分钟线不连续')
            o,h,l,c=map(float,row[1:5])
            if not (0<l<=min(o,c)<=max(o,c)<=h and math.isfinite(h)):
                raise ValueError('分钟价格异常')
            yield start,h,l,c
            start+=MIN


def evaluate(f,asof):
    at,end=local(f['at']),local(f['end'])
    start=(ms(at)+MIN-1)//MIN*MIN
    stop=ms(min(end,asof))//MIN*MIN
    out={'expired':asof>=end,'window_BJ':[show(start),show(stop)]}
    if f['market']!=DEFAULT or stop-start>7*24*60*MIN:
        return dict(out,manual='请按原市场或长周期另查行情')
    if stop<=start:
        return dict(out,manual='尚无完整分钟线')
    path=f.get('path',[])
    touches=[None]*len(path)
    ordered=[]
    levels=f.get('levels',[])
    changes={str(k):{} for k in levels}
    high,low=-math.inf,math.inf
    for t,h,l,c in minutes(start,stop):
        if h>high: high,ht=h,t
        if l<low: low,lt=l,t
        for i,z in enumerate(path):
            a,b=bounds(z)
            if h>=a and l<=b:
                if touches[i] is None: touches[i]=show(t)
                if i==len(ordered) and (not ordered or ordered[-1]!=show(t)):
                    ordered.append(show(t))
        for k in levels:
            hits=changes[str(k)]
            if l<=k: hits.setdefault('low<=',show(t))
            if h>=k: hits.setdefault('high>=',show(t))
            for hours in (1,4):
                if (t+MIN)%(hours*60*MIN)==0 and c!=k:
                    hits.setdefault(str(hours)+'h_close'+('>' if c>k else '<'),[show(t+MIN),c])
    out.update(high=[high,show(ht)],low=[low,show(lt)],close=c,
               first_touch_BJ=touches,ordered_distinct_minutes_BJ=ordered,levels=changes)
    if f.get('price'):
        out['change_pct']=round((c/f['price']-1)*100,4)
    d=f['direction']
    if asof>=end and d!='未指定' and (d=='区间' or f.get('price')):
        if d=='区间':
            lo,hi=bounds(f['range'])
            ok=lo<=c<=hi
        else:
            ok=c>f['price'] if d=='涨' else c<f['price']
        out['direction_hit']=ok
    return out


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['list','save','import','review','note'])
    parser.add_argument('id',nargs='?')
    parser.add_argument('--offline',action='store_true')
    args=parser.parse_args()
    if args.action in ('save','import'):
        return journal(forecast(json.load(sys.stdin),args.action=='import'))
    if args.action=='note':
        n=json.load(sys.stdin)
        if n['status'] not in ('阶段复盘','到期复盘') or not n['text'].strip():
            raise ValueError('复盘状态或正文无效')
        return journal(dict(type='review',ref=args.id,at=fmt(now()),status=n['status'],text=n['text']))
    fs,notes=view(journal())
    if args.action=='list':
        return [{'id':f['id'],'at':f['at'],'end':f['end'],'summary':f['summary'],
                 'status':notes.get(f['id'],{}).get('status')} for f in fs]
    if not fs and not args.id:
        return {'latest':None}
    f=next((x for x in fs if x['id']==args.id),None) if args.id else fs[-1]
    if not f: raise ValueError('找不到编号')
    asof=now()
    out=dict(forecast=f,previous_review=notes.get(f['id']),asof=fmt(asof),
             overdue=[x['id'] for x in fs if x!=f and local(x['end'])<=asof
                      and notes.get(x['id'],{}).get('status')!='到期复盘'])
    if not args.offline:
        try: out['evidence']=evaluate(f,asof)
        except (OSError,ValueError,KeyError,IndexError,TypeError) as exc:
            out['error']=str(exc)
    return out


if __name__=='__main__':
    print(json.dumps(main(),ensure_ascii=False,allow_nan=False))
