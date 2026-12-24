from datetime import datetime, timezone
from typing import List
import math
import pandas as pd
import yfinance as yf
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Stock Screener")
app.mount("/static", StaticFiles(directory="static"), name="static")

DEFAULT_TICKERS = [
    "NVDA", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "AMD", "PLTR",
    "RKLB", "IONQ", "ASTS", "IREN", "APLD", "CRWD", "NET", "MRVL",
    "TSM", "ASML", "NOVO-B.CO", "VWS.CO", "NKT.CO", "DSV.CO",
    "ORSTED.CO", "MAERSK-B.CO", "COLO-B.CO"
]

_cache = {"at": None, "rows": None, "tickers": None}
CACHE_SECONDS = 900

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
    rs = gain / loss.replace(0, float("nan"))
    result = 100 - (100 / (1 + rs))
    if len(result.dropna()) == 0:
        return None
    return safe_num(result.iloc[-1])

def score_stock(ret1m, ret3m, ret1w, rsi, above50, above200, relvol):
    # Momentum-heavy score. Missing inputs are neutral rather than treated as zero.
    parts = []
    weights = []
    def add(value, weight):
        if value is not None:
            parts.append(max(0, min(100, value)) * weight)
            weights.append(weight)

    # Momentum: compare 1m and 3m returns to practical thresholds.
    if ret1m is not None:
        add((ret1m + 10) / 30 * 100, 25)
    if ret3m is not None:
        add((ret3m + 10) / 50 * 100, 25)
    if ret1w is not None:
        add((ret1w + 5) / 15 * 100, 10)

    # RSI: best zone 50-68; penalize very overbought / weak momentum.
    if rsi is not None:
        rsi_score = 100 - abs(rsi - 59) * 2.4
        add(rsi_score, 15)

    if above50 is not None:
        add(100 if above50 else 15, 10)
    if above200 is not None:
        add(100 if above200 else 20, 10)
    if relvol is not None:
        add(min(100, max(0, (relvol - 0.5) * 65)), 5)

    return round(sum(p for p in parts) / sum(weights)) if weights else None

def analyse_frame(ticker, df):
    if df is None or df.empty or "Close" not in df:
        return None
    close = df["Close"].dropna()
    volume = df["Volume"].dropna() if "Volume" in df else pd.Series(dtype=float)
    if len(close) < 30:
        return None

    last = safe_num(close.iloc[-1])
    def ret(days):
        if len(close) <= days:
            return None
        base = safe_num(close.iloc[-(days + 1)])
        return ((last / base) - 1) * 100 if last and base else None

    ma50 = safe_num(close.tail(50).mean()) if len(close) >= 50 else None
    ma200 = safe_num(close.tail(200).mean()) if len(close) >= 200 else None
    rsi = calc_rsi(close)
    avg_vol = safe_num(volume.tail(20).mean()) if len(volume) >= 20 else None
    current_vol = safe_num(volume.iloc[-1]) if len(volume) else None
    relvol = current_vol / avg_vol if current_vol and avg_vol else None
    r1w, r1m, r3m = ret(5), ret(21), ret(63)
    above50 = last > ma50 if ma50 else None
    above200 = last > ma200 if ma200 else None
    score = score_stock(r1m, r3m, r1w, rsi, above50, above200, relvol)

    return {
        "ticker": ticker,
        "price": last,
        "currency": "",
        "return_1w": safe_num(r1w),
        "return_1m": safe_num(r1m),
        "return_3m": safe_num(r3m),
        "rsi": safe_num(rsi),
        "ma50": ma50,
        "ma200": ma200,
        "above50": above50,
        "above200": above200,
        "relative_volume": safe_num(relvol),
        "score": score,
    }

@app.get("/")
def index():
    return FileResponse("static/index.html")

@app.get("/api/defaults")
def defaults():
    return {"tickers": DEFAULT_TICKERS}

@app.get("/api/screen")
def screen(tickers: str = Query(",".join(DEFAULT_TICKERS))):
    requested = list(dict.fromkeys(t.strip().upper() for t in tickers.split(",") if t.strip()))
    if not requested:
        raise HTTPException(400, "Tilføj mindst én ticker.")
    if len(requested) > 60:
        raise HTTPException(400, "Maksimalt 60 aktier pr. hentning i gratisversionen.")

    now = datetime.now(timezone.utc)
    if (_cache["rows"] is not None and _cache["tickers"] == requested
            and _cache["at"] and (now - _cache["at"]).total_seconds() < CACHE_SECONDS):
        return {"updated_at": _cache["at"].isoformat(), "cached": True, "results": _cache["rows"]}

    try:
        raw = yf.download(
            tickers=requested, period="1y", interval="1d",
            group_by="ticker", auto_adjust=True, threads=True,
            progress=False, timeout=20
        )
    except Exception as exc:
        raise HTTPException(502, f"Kunne ikke hente data fra Yahoo Finance: {str(exc)[:180]}")

    results = []
    for ticker in requested:
        try:
            if len(requested) == 1:
                frame = raw
            elif isinstance(raw.columns, pd.MultiIndex) and ticker in raw.columns.get_level_values(0):
                frame = raw[ticker].copy()
            else:
                continue
            row = analyse_frame(ticker, frame)
            if row:
                results.append(row)
        except Exception:
            continue

    results.sort(key=lambda x: x["score"] if x["score"] is not None else -1, reverse=True)
    _cache.update({"at": now, "rows": results, "tickers": requested})
    return {"updated_at": now.isoformat(), "cached": False, "results": results}

@app.get("/health")
def health():
    return {"status": "ok"}
