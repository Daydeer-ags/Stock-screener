from datetime import datetime, timezone
import math
import time
import threading
import os
import json
import urllib.parse
import urllib.request
import urllib.error
import pandas as pd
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
MODEL_VERSION = "1.1"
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

    close = pd.to_numeric(df['Close'], errors='coerce').dropna()

    if len(close) < 30:
        return None

    last = safe_num(close.iloc[-1])
    if last is None or last <= 0:
        return None

    def ret(days):
        if len(close) <= days:
            return None
        base = safe_num(close.iloc[-(days + 1)])
        return (last / base - 1) * 100 if base and base > 0 else None

    ma50 = safe_num(close.tail(50).mean()) if len(close) >= 50 else None
    ma200 = safe_num(close.tail(200).mean()) if len(close) >= 200 else None

    rsi = calc_rsi(close)

    # Relativ volumen: seneste handelsdag sammenlignes
    # med de 20 foregående handelsdage.
    rv = None

    if 'Volume' in df:
        volume = pd.to_numeric(df['Volume'], errors='coerce')
        volume = volume.reindex(close.index)

        if len(volume) >= 21:
            latest_volume = safe_num(volume.iloc[-1])
            previous_volumes = volume.iloc[-21:-1]

            # Kræv 20 gyldige volumendage uden datoforskydning.
            if (
                latest_volume is not None
                and len(previous_volumes) == 20
                and previous_volumes.notna().all()
            ):
                avg_volume = safe_num(previous_volumes.mean())

                if avg_volume is not None and avg_volume > 0:
                    rv = latest_volume / avg_volume

    w, m, q = ret(5), ret(21), ret(63)

    a50 = bool(last > ma50) if ma50 is not None else None
    a200 = bool(last > ma200) if ma200 is not None else None

    return {
        'ticker': ticker,
        'price': last,
        'currency': '',
        'return_1w': safe_num(w),
        'return_1m': safe_num(m),
        'return_3m': safe_num(q),
        'rsi': rsi,
        'ma50': ma50,
        'ma200': ma200,
        'above50': a50,
        'above200': a200,
        'relative_volume': safe_num(rv),
        'score': score_stock(m, q, w, rsi, a50, a200, rv)
    }

@app.get('/')
def index():
    return FileResponse('static/index.html')

@app.get('/api/defaults')
def defaults():
    return {'tickers':DEFAULT_TICKERS}


# Local symbol directory: search does not call Yahoo Finance.
# Yahoo Finance remains the source for prices and historical market data.
STOCK_DIRECTORY = [{"symbol":"AAPL","name":"Apple","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"MSFT","name":"Microsoft","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"NVDA","name":"Nvidia","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"AMZN","name":"Amazon","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"GOOGL","name":"Alphabet Class A","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"GOOG","name":"Alphabet Class C","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"META","name":"Meta Platforms","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"AVGO","name":"Broadcom","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"AMD","name":"Advanced Micro Devices","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"INTC","name":"Intel","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"QCOM","name":"Qualcomm","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"MU","name":"Micron Technology","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"TSM","name":"Taiwan Semiconductor Manufacturing","exchange":"NYSE","type":"EQUITY"},{"symbol":"ASML","name":"ASML Holding","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"ARM","name":"Arm Holdings","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"MRVL","name":"Marvell Technology","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"ORCL","name":"Oracle","exchange":"NYSE","type":"EQUITY"},{"symbol":"PLTR","name":"Palantir Technologies","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"SNOW","name":"Snowflake","exchange":"NYSE","type":"EQUITY"},{"symbol":"NET","name":"Cloudflare","exchange":"NYSE","type":"EQUITY"},{"symbol":"CRWD","name":"CrowdStrike","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"DDOG","name":"Datadog","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"NOW","name":"ServiceNow","exchange":"NYSE","type":"EQUITY"},{"symbol":"ADBE","name":"Adobe","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"CRM","name":"Salesforce","exchange":"NYSE","type":"EQUITY"},{"symbol":"TSLA","name":"Tesla","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"NFLX","name":"Netflix","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"UBER","name":"Uber Technologies","exchange":"NYSE","type":"EQUITY"},{"symbol":"SHOP","name":"Shopify","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"MELI","name":"MercadoLibre","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"COIN","name":"Coinbase","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"HOOD","name":"Robinhood Markets","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"XYZ","name":"Block","exchange":"NYSE","type":"EQUITY"},{"symbol":"PYPL","name":"PayPal","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"V","name":"Visa","exchange":"NYSE","type":"EQUITY"},{"symbol":"MA","name":"Mastercard","exchange":"NYSE","type":"EQUITY"},{"symbol":"BRK-B","name":"Berkshire Hathaway Class B","exchange":"NYSE","type":"EQUITY"},{"symbol":"JPM","name":"JPMorgan Chase","exchange":"NYSE","type":"EQUITY"},{"symbol":"GS","name":"Goldman Sachs","exchange":"NYSE","type":"EQUITY"},{"symbol":"WMT","name":"Walmart","exchange":"NYSE","type":"EQUITY"},{"symbol":"COST","name":"Costco","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"LLY","name":"Eli Lilly","exchange":"NYSE","type":"EQUITY"},{"symbol":"JNJ","name":"Johnson & Johnson","exchange":"NYSE","type":"EQUITY"},{"symbol":"KO","name":"Coca-Cola","exchange":"NYSE","type":"EQUITY"},{"symbol":"XOM","name":"Exxon Mobil","exchange":"NYSE","type":"EQUITY"},{"symbol":"CVX","name":"Chevron","exchange":"NYSE","type":"EQUITY"},{"symbol":"ALAB","name":"Astera Labs","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"ASTF","name":"AstroForge","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"IONQ","name":"IonQ","exchange":"NYSE","type":"EQUITY"},{"symbol":"RGTI","name":"Rigetti Computing","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"QBTS","name":"D-Wave Quantum","exchange":"NYSE","type":"EQUITY"},{"symbol":"QUBT","name":"Quantum Computing Inc","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"QNC.V","name":"Quantum eMotion","exchange":"TSXV","type":"EQUITY"},{"symbol":"RKLB","name":"Rocket Lab","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"ASTS","name":"AST SpaceMobile","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"RDW","name":"Redwire","exchange":"NYSE","type":"EQUITY"},{"symbol":"LUNR","name":"Intuitive Machines","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"PL","name":"Planet Labs","exchange":"NYSE","type":"EQUITY"},{"symbol":"IREN","name":"IREN","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"APLD","name":"Applied Digital","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"CIFR","name":"Cipher Mining","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"CLSK","name":"CleanSpark","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"CORZ","name":"Core Scientific","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"WULF","name":"TeraWulf","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"ONDS","name":"Ondas Holdings","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"AVAV","name":"AeroVironment","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"KTOS","name":"Kratos Defense","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"VRT","name":"Vertiv","exchange":"NYSE","type":"EQUITY"},{"symbol":"SMCI","name":"Super Micro Computer","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"NBIS","name":"Nebius Group","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"TEM","name":"Tempus AI","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"SOUN","name":"SoundHound AI","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"AI","name":"C3.ai","exchange":"NYSE","type":"EQUITY"},{"symbol":"TE","name":"T1 Energy","exchange":"NYSE","type":"EQUITY"},{"symbol":"SMR","name":"NuScale Power","exchange":"NYSE","type":"EQUITY"},{"symbol":"OKLO","name":"Oklo","exchange":"NYSE","type":"EQUITY"},{"symbol":"CCJ","name":"Cameco","exchange":"NYSE","type":"EQUITY"},{"symbol":"NNE","name":"Nuclear Energy","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"MP","name":"MP Materials","exchange":"NYSE","type":"EQUITY"},{"symbol":"B","name":"Barrick Mining","exchange":"NYSE","type":"EQUITY"},{"symbol":"NEM","name":"Newmont","exchange":"NYSE","type":"EQUITY"},{"symbol":"HUT","name":"Hut 8","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"BTDR","name":"Bitdeer Technologies","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"SIVE.ST","name":"Sivers Semiconductors","exchange":"STO","type":"EQUITY"},{"symbol":"NOVO-B.CO","name":"Novo Nordisk","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"VWS.CO","name":"Vestas Wind Systems","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"NKT.CO","name":"NKT","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"DSV.CO","name":"DSV","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"ORSTED.CO","name":"Ørsted","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"MAERSK-B.CO","name":"A.P. Møller - Mærsk B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"COLO-B.CO","name":"Coloplast B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"DANSKE.CO","name":"Danske Bank","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"JYSK.CO","name":"Jyske Bank","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"TRYG.CO","name":"Tryg","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"GMAB.CO","name":"Genmab","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"DEMANT.CO","name":"Demant","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"PNDORA.CO","name":"Pandora","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"ROCK-B.CO","name":"Rockwool B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"CARL-B.CO","name":"Carlsberg B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"ISS.CO","name":"ISS","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"AMBU-B.CO","name":"Ambu B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"BAVA.CO","name":"Bavarian Nordic","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"FLS.CO","name":"FLSmidth","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"ALK-B.CO","name":"ALK-Abelló B","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"SYDB.CO","name":"Sydbank","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"SPNO.CO","name":"Spar Nord Bank","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"TRMD","name":"TORM","exchange":"NASDAQ","type":"EQUITY"},{"symbol":"DNORD.CO","name":"D/S Norden","exchange":"Copenhagen","type":"EQUITY"},{"symbol":"EQNR","name":"Equinor","exchange":"NYSE","type":"EQUITY"},{"symbol":"NDA-FI.HE","name":"Nordea","exchange":"Helsinki","type":"EQUITY"},{"symbol":"INVE-B.ST","name":"Investor AB B","exchange":"Stockholm","type":"EQUITY"},{"symbol":"VOLV-B.ST","name":"Volvo B","exchange":"Stockholm","type":"EQUITY"},{"symbol":"SAAB-B.ST","name":"Saab B","exchange":"Stockholm","type":"EQUITY"},{"symbol":"SPOT","name":"Spotify","exchange":"NYSE","type":"EQUITY"},{"symbol":"ERIC-B.ST","name":"Ericsson B","exchange":"Stockholm","type":"EQUITY"},{"symbol":"KOG.OL","name":"Kongsberg Gruppen","exchange":"Oslo","type":"EQUITY"},{"symbol":"ATCO-A.ST","name":"Atlas Copco A","exchange":"Stockholm","type":"EQUITY"},{"symbol":"SPY","name":"SPDR S&P 500 ETF Trust","exchange":"NYSE Arca","type":"ETF"},{"symbol":"QQQ","name":"Invesco QQQ Trust","exchange":"NASDAQ","type":"ETF"},{"symbol":"VOO","name":"Vanguard S&P 500 ETF","exchange":"NYSE Arca","type":"ETF"},{"symbol":"IVV","name":"iShares Core S&P 500 ETF","exchange":"NYSE Arca","type":"ETF"},{"symbol":"VTI","name":"Vanguard Total Stock Market ETF","exchange":"NYSE Arca","type":"ETF"},{"symbol":"URTH","name":"iShares MSCI World ETF","exchange":"NYSE Arca","type":"ETF"},{"symbol":"SOXX","name":"iShares Semiconductor ETF","exchange":"NASDAQ","type":"ETF"},{"symbol":"SMH","name":"VanEck Semiconductor ETF","exchange":"NASDAQ","type":"ETF"},{"symbol":"ARKK","name":"ARK Innovation ETF","exchange":"NYSE Arca","type":"ETF"},{"symbol":"BOTZ","name":"Global X Robotics & AI ETF","exchange":"NASDAQ","type":"ETF"},{"symbol":"IWM","name":"iShares Russell 2000 ETF","exchange":"NYSE Arca","type":"ETF"}]

@app.get('/api/search')
def search_stocks(q: str = Query(..., min_length=1, max_length=80)):
    """Search the local company/ticker directory; no external request is made."""
    import unicodedata
    query = unicodedata.normalize('NFKD', q.strip().casefold())
    query = ''.join(ch for ch in query if not unicodedata.combining(ch))
    if not query:
        return {'results': []}

    def norm(value):
        value = unicodedata.normalize('NFKD', str(value).casefold())
        return ''.join(ch for ch in value if not unicodedata.combining(ch))

    matches = []
    for item in STOCK_DIRECTORY:
        name = norm(item['name'])
        symbol = norm(item['symbol'])
        words = name.split()
        if query == symbol:
            rank = 0
        elif symbol.startswith(query):
            rank = 1
        elif name.startswith(query):
            rank = 2
        elif any(word.startswith(query) for word in words):
            rank = 3
        elif query in name or query in symbol:
            rank = 4
        else:
            continue
        matches.append((rank, item['name'].casefold(), item))

    matches.sort(key=lambda x: (x[0], x[1]))
    return {'results': [item for _, _, item in matches[:15]]}

# Daily market data providers. Keep Yahoo ticker format in the UI.
_provider_cache = {}

def provider_json(base, params):
    url = base + '?' + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={'User-Agent': 'StockScreener/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'Dataleverandør svarede HTTP {exc.code}') from None
    except Exception:
        raise RuntimeError('Kunne ikke kontakte dataleverandøren') from None

def fetch_provider_history(ticker):
    markets = {'.CO': 'XCSE', '.ST': 'XSTO', '.OL': 'XOSL', '.HE': 'XHEL'}
    suffix = next((s for s in markets if ticker.endswith(s)), None)
    if suffix:
        mic = markets[suffix]
        key = os.getenv('SPARCERO_API_KEY')
        if not key:
            raise RuntimeError('SPARCERO_API_KEY mangler')
        symbol = ticker[:-len(suffix)]
        cache_key = (symbol, mic)
        isin = _provider_cache.get(cache_key)
        if not isin:
            mapping = provider_json('https://mapper.sparcero.com/api/1.0/ticker/' + urllib.parse.quote(symbol, safe=''), {'mic': mic, 'api_key': key})
            isins = mapping.get('isins') or []
            if mapping.get('ambiguous') or len(isins) != 1:
                raise RuntimeError('Ingen entydig ISIN for ticker og børs')
            isin = isins[0]
            _provider_cache[cache_key] = isin
        history = provider_json('https://mifid.sparcero.com/api/1.0/cgi/eod/', {'isin': isin, 'operatingVenue': mic, 'api_key': key})
        if not isinstance(history, dict) or not history:
            raise RuntimeError('Ingen historik fra Sparcero')
        currency, bars = next(iter(history.items()))
        if not isinstance(bars, dict):
            raise RuntimeError('Ukendt kursformat fra Sparcero')
        records = []
        for date, bar in bars.items():
            if isinstance(bar, dict):
                records.append({'Date': date, 'Close': bar.get('c'), 'Volume': bar.get('v')})
        df = pd.DataFrame(records)
        if df.empty:
            raise RuntimeError('Ingen kursrækker fra Sparcero')
        df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
        df['Close'] = pd.to_numeric(df['Close'], errors='coerce')
        df['Volume'] = pd.to_numeric(df['Volume'], errors='coerce')
        df = df.dropna(subset=['Date', 'Close']).sort_values('Date').set_index('Date')
        return df, currency, 'Sparcero'
    key = os.getenv('TWELVE_DATA_API_KEY')
    if not key:
        raise RuntimeError('TWELVE_DATA_API_KEY mangler')
    payload = provider_json('https://api.twelvedata.com/time_series', {'symbol': ticker, 'interval': '1day', 'outputsize': 260, 'apikey': key})
    if payload.get('status') == 'error' or not payload.get('values'):
        raise RuntimeError('Twelve Data returnerede ingen kursdata')
    df = pd.DataFrame(payload['values']).rename(columns={'datetime':'Date', 'close':'Close', 'volume':'Volume'})
    df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    df['Close'] = pd.to_numeric(df['Close'], errors='coerce')
    if 'Volume' not in df: df['Volume'] = float('nan')
    df['Volume'] = pd.to_numeric(df['Volume'], errors='coerce')
    df = df.dropna(subset=['Date', 'Close']).sort_values('Date').set_index('Date')
    return df, payload.get('meta', {}).get('currency', ''), 'Twelve Data'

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
        cached = True
        for ticker in requested:
            now = time.time()
            entry = _cache.get(ticker)
            if entry and now - entry['time'] < CACHE_SECONDS:
                continue
            cached = False
            if now < _blocked_until:
                failed.append(ticker)
                continue
            wait = REQUEST_DELAY - (now - _last_request)
            if wait > 0: time.sleep(wait)
            _last_request = time.time()
            try:
                df, currency, provider = fetch_provider_history(ticker)
                row = analyse_frame(ticker, df)
                if row is not None:
                    row['currency'] = currency
                    row['provider'] = provider
                    row['price_date'] = df.index[-1].date().isoformat()
                if row is None:
                    failed.append(ticker)
                    continue
                _cache[ticker] = {'row':row, 'time':time.time()}
            except Exception as exc:
                failed.append(ticker)
                print(f'Download failed for {ticker}: {type(exc).__name__}: {exc}', flush=True)
        results = []
        for ticker in requested:
            entry = _cache.get(ticker)
            if entry:
                row = dict(entry['row'])
                row['stale'] = time.time() - entry['time'] >= CACHE_SECONDS
                row['fetched_at'] = datetime.fromtimestamp(entry['time'], timezone.utc).isoformat()
                results.append(row)
        if not results:
            raise HTTPException(503, 'Ingen aktiedata tilgængelige. Se Render Logs og prøv igen senere.')
        return {
            'model_version': MODEL_VERSION,
            'updated_at': datetime.now(timezone.utc).isoformat(),
            'cached': cached,
            'results': results,
            'failed': failed,
            'retry_after_seconds': max(
                0, math.ceil(_blocked_until - time.time())
            )
        }
    finally:
        _lock.release()


@app.get('/api/test-data')
def test_data(symbol: str = Query('NVDA', min_length=1, max_length=30)):
    """Diagnostic endpoint: test Twelve Data without exposing the API key."""
    api_key = os.getenv('TWELVE_DATA_API_KEY')
    if not api_key:
        raise HTTPException(503, 'TWELVE_DATA_API_KEY mangler i Render Environment.')

    # Keep this diagnostic intentionally narrow: one daily-series request.
    params = urllib.parse.urlencode({
        'symbol': symbol.strip().upper(),
        'interval': '1day',
        'outputsize': 260,
        'apikey': api_key,
    })
    url = 'https://api.twelvedata.com/time_series?' + params
    request = urllib.request.Request(url, headers={'User-Agent': 'StockScreener/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        # Do not return request URL or API key in error details.
        raise HTTPException(502, f'Twelve Data svarede med HTTP {exc.code}.')
    except Exception as exc:
        print(f'Twelve Data test request failed: {type(exc).__name__}: {exc}', flush=True)
        raise HTTPException(502, 'Kunne ikke kontakte Twelve Data. Se Render Logs.')

    if payload.get('status') == 'error' or 'values' not in payload:
        message = payload.get('message') or payload.get('code') or 'Ukendt API-fejl'
        print(f'Twelve Data returned an API error for {symbol}: {message}', flush=True)
        raise HTTPException(502, f'Twelve Data kunne ikke hente {symbol}: {message}')

    values = payload.get('values') or []
    if not values:
        raise HTTPException(502, f'Twelve Data returnerede ingen kursrækker for {symbol}.')

    latest = values[0]
    return {
        'provider': 'Twelve Data',
        'symbol': payload.get('meta', {}).get('symbol', symbol.strip().upper()),
        'exchange': payload.get('meta', {}).get('exchange'),
        'currency': payload.get('meta', {}).get('currency'),
        'rows_returned': len(values),
        'latest_date': latest.get('datetime'),
        'latest_close': latest.get('close'),
        'test': 'success',
    }


@app.get('/api/test-sparcero')
def test_sparcero(symbol: str = Query('NOVO-B', min_length=1, max_length=30), mic: str = Query('XCSE', min_length=3, max_length=8)):
    """Diagnostic endpoint: resolve a ticker to ISIN and fetch one exchange's daily history."""
    api_key = os.getenv('SPARCERO_API_KEY')
    if not api_key:
        raise HTTPException(503, 'SPARCERO_API_KEY mangler i Render Environment.')

    headers = {'User-Agent': 'StockScreener/1.0'}

    def get_json(url):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            print(f'Sparcero request failed with HTTP {exc.code} for endpoint {urllib.parse.urlsplit(url).path}', flush=True)
            raise HTTPException(502, f'Sparcero svarede med HTTP {exc.code}.')
        except HTTPException:
            raise
        except Exception as exc:
            print(f'Sparcero request failed: {type(exc).__name__}: {exc}', flush=True)
            raise HTTPException(502, 'Kunne ikke kontakte Sparcero. Se Render Logs.')

    clean_symbol = symbol.strip().upper()
    clean_mic = mic.strip().upper()
    resolver_query = urllib.parse.urlencode({'mic': clean_mic, 'api_key': api_key})
    resolver_url = 'https://mapper.sparcero.com/api/1.0/ticker/' + urllib.parse.quote(clean_symbol, safe='') + '?' + resolver_query
    mapping = get_json(resolver_url)
    isins = mapping.get('isins') or []
    if not isins:
        raise HTTPException(404, f'Sparcero fandt ingen ISIN for {clean_symbol} på {clean_mic}.')
    if mapping.get('ambiguous') or len(isins) != 1:
        raise HTTPException(409, f'Tickeren {clean_symbol} er ikke entydig på {clean_mic}; der blev fundet {len(isins)} ISIN-numre.')

    isin = isins[0]
    history_query = urllib.parse.urlencode({'isin': isin, 'operatingVenue': clean_mic, 'api_key': api_key})
    history_url = 'https://mifid.sparcero.com/api/1.0/cgi/eod/?' + history_query
    history = get_json(history_url)
    if not isinstance(history, dict) or not history:
        raise HTTPException(502, 'Sparcero returnerede ingen historiske kursdata.')

    currency, bars = next(iter(history.items()))
    if not isinstance(bars, dict) or not bars:
        raise HTTPException(502, 'Sparcero returnerede ingen daglige kursrækker.')
    dates = sorted(bars.keys())
    latest_date = dates[-1]
    latest_bar = bars[latest_date]
    return {
        'provider': 'Sparcero',
        'symbol': clean_symbol,
        'exchange': clean_mic,
        'isin': isin,
        'currency': currency,
        'rows_returned': len(bars),
        'latest_date': latest_date,
        'latest_close': latest_bar.get('c'),
        'test': 'success',
    }

@app.get('/health')
def health():
    return {'status':'ok'}

