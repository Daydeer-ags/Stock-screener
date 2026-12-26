from datetime import datetime, timezone
import math
import time
import threading
import pandas as pd
import yfinance as yf
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title='Stock Screener')
app.mount('/static', StaticFiles(directory='static'), name='static')
DEFAULT_TICKERS = [
    'NVDA','MSFT','AMZN','GOOGL','META','AVGO','AMD','PLTR',
    'RKLB','IONQ','ASTS','IREN','APLD','CRWD','NET','MRVL',
    'TSM','ASML','NOVO-B.CO','VWS.CO','NKT.CO','DSV.CO',
    'ORSTED.CO','MAERSK-B.CO','COLO-B.CO'
]
CACHE_SECONDS = 1800
REQUEST_DELAY = 1.0
RATE_LIMIT_COOLDOWN = 300
_cache = {}
_lock = threading.Lock()
_last_request = 0.0
_blocked_until = 0.0

def safe_num(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None

def calc_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/period, adjust=False).mean()
    loss = -delta.clip(upper=0).ewm(alpha=1/period, adjust=False).mean()
    g, l = safe_num(gain.iloc[-1]), safe_num(loss.iloc[-1])
    if g is None or l is None:
        return None
    if l == 0:
        return 100.0 if g > 0 else 50.0
    return safe_num(100 - 100 / (1 + g / l))

def score_stock(ret1m, ret3m, ret1w, rsi, above50, above200, relvol):
    parts, weights = [], []
    def add(value, weight):
        if value is not None:
            parts.append(max(0, min(100, value)) * weight)
            weights.append(weight)
    if ret1m is not None: add((ret1m + 10) / 30 * 100, 25)
    if ret3m is not None: add((ret3m + 10) / 50 * 100, 25)
    if ret1w is not None: add((ret1w + 5) / 15 * 100, 10)
    if rsi is not None: add(100 - abs(rsi - 59) * 2.4, 15)
    if above50 is not None: add(100 if above50 else 15, 10)
    if above200 is not None: add(100 if above200 else 20, 10)
    if relvol is not None: add((relvol - 0.5) * 65, 5)
    return round(sum(parts) / sum(weights)) if weights else None

def analyse_frame(ticker, df):
    if df is None or df.empty or 'Close' not in df:
        return None
    close = df['Close'].dropna()
    volume = df['Volume'].dropna() if 'Volume' in df else pd.Series(dtype=float)
    if len(close) < 30:
        return None
    last = safe_num(close.iloc[-1])
    if last is None or last <= 0:
        return None
    def ret(days):
        if len(close) <= days: return None
        base = safe_num(close.iloc[-(days + 1)])
        return (last / base - 1) * 100 if base and base > 0 else None
    ma50 = safe_num(close.tail(50).mean()) if len(close) >= 50 else None
    ma200 = safe_num(close.tail(200).mean()) if len(close) >= 200 else None
    rsi = calc_rsi(close)
    avg = safe_num(volume.tail(20).mean()) if len(volume) >= 20 else None
    vol = safe_num(volume.iloc[-1]) if len(volume) else None
    rv = vol / avg if vol is not None and avg and avg > 0 else None
    w, m, q = ret(5), ret(21), ret(63)
    a50 = bool(last > ma50) if ma50 is not None else None
    a200 = bool(last > ma200) if ma200 is not None else None
    return {'ticker':ticker, 'price':last, 'currency':'',
        'return_1w':safe_num(w), 'return_1m':safe_num(m), 'return_3m':safe_num(q),
        'rsi':rsi, 'ma50':ma50, 'ma200':ma200, 'above50':a50, 'above200':a200,
        'relative_volume':safe_num(rv), 'score':score_stock(m,q,w,rsi,a50,a200,rv)}

@app.get('/')
def index():
    return FileResponse('static/index.html')

@app.get('/api/defaults')
def defaults():
    return {'tickers':DEFAULT_TICKERS}


@app.get('/api/search')
def search_stocks(q: str = Query(..., min_length=1, max_length=80)):
    """Search Yahoo Finance by company name or ticker and return selectable symbols."""
    query = q.strip()
    if not query:
        return {'results': []}
    try:
        search = yf.Search(query, max_results=10, news_count=0, lists_count=0)
        if isinstance(search, dict):
            quotes = search.get('quotes', [])
        else:
            quotes = getattr(search, 'quotes', []) or []
        results = []
        seen = set()
        for item in quotes:
            if not isinstance(item, dict):
                continue
            symbol = (item.get('symbol') or '').strip().upper()
            quote_type = (item.get('quoteType') or '').upper()
            if not symbol or symbol in seen or quote_type not in ('EQUITY', 'ETF'):
                continue
            seen.add(symbol)
            name = item.get('shortname') or item.get('longname') or item.get('displayName') or symbol
            exchange = item.get('exchDisp') or item.get('exchange') or ''
            results.append({'symbol': symbol, 'name': str(name), 'exchange': str(exchange), 'type': quote_type})
        return {'results': results}
    except Exception as exc:
        print(f'Stock search failed for {query!r}: {exc}', flush=True)
        raise HTTPException(502, 'Aktiesøgningen kunne ikke gennemføres lige nu. Prøv igen om lidt.')

@app.get('/api/screen')
def screen(tickers: str = Query(','.join(DEFAULT_TICKERS))):
    global _last_request, _blocked_until
    requested = list(dict.fromkeys(t.strip().upper() for t in tickers.split(',') if t.strip()))
    if not requested or len(requested) > 60:
        raise HTTPException(400, 'Angiv mellem 1 og 60 aktier.')
    if not _lock.acquire(blocking=False):
        raise HTTPException(503, 'En hentning er allerede i gang. Prøv igen senere.')
    try:
        failed = []
        for ticker in requested:
            now = time.time()
            entry = _cache.get(ticker)
            if entry and now - entry['time'] < CACHE_SECONDS:
                continue
            if now < _blocked_until:
                failed.append(ticker)
                continue
            wait = REQUEST_DELAY - (now - _last_request)
            if wait > 0: time.sleep(wait)
            _last_request = time.time()
            try:
                df = yf.Ticker(ticker).history(period='1y', interval='1d',
                    auto_adjust=True, timeout=15, raise_errors=True)
                row = analyse_frame(ticker, df)
                if row is None:
                    failed.append(ticker)
                    continue
                _cache[ticker] = {'row':row, 'time':time.time()}
            except Exception as exc:
                failed.append(ticker)
                message = (type(exc).__name__ + ' ' + str(exc)).lower()
                if 'ratelimit' in message or 'rate limit' in message or 'too many' in message or '429' in message:
                    _blocked_until = time.time() + RATE_LIMIT_COOLDOWN
                    print('Yahoo rate limit; waiting before next attempt.', flush=True)
                else:
                    print(f'Download failed for {ticker}: {exc}', flush=True)
        results = []
        for ticker in requested:
            entry = _cache.get(ticker)
            if entry:
                row = dict(entry['row'])
                row['stale'] = time.time() - entry['time'] >= CACHE_SECONDS
                row['fetched_at'] = datetime.fromtimestamp(entry['time'], timezone.utc).isoformat()
                results.append(row)
        if not results:
            raise HTTPException(503, 'Ingen aktiedata tilgængelige. Yahoo kan have begrænset adgangen. Prøv igen senere.')
        results.sort(key=lambda x: x['score'] if x['score'] is not None else -1, reverse=True)
        return {'updated_at':datetime.now(timezone.utc).isoformat(), 'cached':not failed,
            'results':results, 'failed':failed,
            'retry_after_seconds':max(0, math.ceil(_blocked_until - time.time()))}
    finally:
        _lock.release()

@app.get('/health')
def health():
    return {'status':'ok'}

