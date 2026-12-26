#!/usr/bin/env python3
"""Read-only BTCUSDT market snapshot. Python 3.9+, standard library only."""
import json
import math
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen
from urllib.error import HTTPError

BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
SPOT = 'https://api.binance.com/api/v3/'
FUT = 'https://fapi.binance.com/'
PERIODS = {'15m': (HOUR // 4, 6), '1h': (HOUR, 18), '4h': (4*HOUR, 14), '1d': (24*HOUR, 15)}
URLS = {
    'ticker': SPOT+'ticker/24hr?symbol=BTCUSDT',
    'oi': FUT+'fapi/v1/openInterest?symbol=BTCUSDT',
    'oi_hist': FUT+'futures/data/openInterestHist?symbol=BTCUSDT&period=1h&limit=26',
    'funding': FUT+'fapi/v1/premiumIndex?symbol=BTCUSDT',
}
for interval, (_, count) in PERIODS.items():
    URLS[interval] = SPOT+f'klines?symbol=BTCUSDT&interval={interval}&limit={count+22}'


def stamp(ms):
    return datetime.fromtimestamp(ms/1000, BJ).strftime('%Y-%m-%d %H:%M:%S')


def number(x):
    v = float(x)
    if not math.isfinite(v):
        raise ValueError('non-finite value')
    return v


def fetch(key):
    for attempt in range(2):
        try:
            with urlopen(URLS[key], timeout=7) as res:
                return json.load(res)
        except HTTPError as exc:
            if exc.code < 500 or attempt:
                raise
        except (OSError, ValueError):
            if attempt:
                raise
        time.sleep(0.35)


def fresh(ts, now):
    if not -30_000 <= now - ts <= 120_000:
        raise ValueError('timestamp out of range: '+stamp(ts))


def candles(rows, period, now):
    step, count = PERIODS[period]
    start = now // step * step
    closed = [r for r in rows if int(r[6]) < start]
    if len(closed) < count+20 or int(closed[-1][6]) != start-1:
        raise ValueError('latest closed bar or lookback unavailable')
    if any(int(r[0]) != start-(len(closed)-i)*step or int(r[6]) != int(r[0])+step-1
           for i, r in enumerate(closed)):
        raise ValueError('bar timestamps are not continuous')
    result = []
    for i in range(len(closed)-count, len(closed)):
        r = closed[i]
        o,h,l,c,v = map(number,r[1:6])
        buy = number(r[9])
        if not (0 < l <= min(o,c) <= max(o,c) <= h and 0 <= buy <= v):
            raise ValueError('bad OHLC or volume')
        base = statistics.median(number(x[5]) for x in closed[i-20:i])
        result.append([stamp(int(r[0]))[5:16],o,h,l,c,round(v,2),
                       round(v/base,2) if base else None,
                       round(100*buy/v,1) if v else None,round(2*buy-v,2)])
    return {'closed': result, 'next_close_BJ': stamp(start+step)}


def parse(key, r, now):
    if key in PERIODS:
        return candles(r,key,now)
    if key=='oi_hist':
        pairs = [(int(x['timestamp']),number(x['sumOpenInterest'])) for x in r
                 if int(x['timestamp']) <= now]
        if not pairs or now-pairs[-1][0] > HOUR+120_000 or any(
                b[0]-a[0]!=HOUR for a,b in zip(pairs,pairs[1:])):
            raise ValueError('missing or stale OI history')
        return [[stamp(t)[5:16],round(v,3)] for t,v in pairs[-25:]]
    if r['symbol'] != 'BTCUSDT':
        raise ValueError('wrong symbol')
    ts = int(r['closeTime' if key=='ticker' else 'time'])
    fresh(ts,now)
    if key=='ticker':
        return dict(time_BJ=stamp(ts),last=number(r['lastPrice']),high24=number(r['highPrice']),
                    low24=number(r['lowPrice']),change24_pct=number(r['priceChangePercent']))
    if key=='oi':
        return dict(time_BJ=stamp(ts),BTC=number(r['openInterest']))
    return dict(time_BJ=stamp(ts),mark=number(r['markPrice']),index=number(r['indexPrice']),
                lastFundingRate_pct=round(100*number(r['lastFundingRate']),7),
                nextFunding_BJ=stamp(int(r['nextFundingTime'])))


def main():
    cutoff = int(time.time()*1000)
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = {key:pool.submit(fetch,key) for key in URLS}
    now = int(time.time()*1000)
    out = dict(symbol='BTCUSDT',checked_BJ=stamp(now),bars_asof_BJ=stamp(cutoff),sources=URLS,errors={},
               columns=['open_BJ','open','high','low','close','BTC','vol_vs_prev20_median',
                        'taker_buy_pct','taker_buy_minus_sell_BTC'],
               oi_hist_columns=['time_BJ','BTC'])
    for key,job in jobs.items():
        try:
            out[key] = parse(key,job.result(),cutoff if key in PERIODS else now)
        except Exception as exc:
            out['errors'][key] = f'{type(exc).__name__}: {exc}'
    print(json.dumps(out,ensure_ascii=False,allow_nan=False))
    return 0 if all(k in out for k in ('ticker','1h','4h')) else 1


if __name__=='__main__':
    sys.exit(main())
