"""Export NQ futures intraday bars (incl. overnight/Globex) from Yahoo's chart API for the
dashboard's Build backtester. Manual job: writes out/intraday_<sym>_<interval>.json
(raw timestamps + OHLCV). Education/research use only."""
import json, os, sys, time, urllib.request
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
JOBS = [("NQ=F", "1h", "730d"), ("NQ=F", "5m", "60d"), ("NQ=F", "15m", "60d"),
        ("NQ=F", "1d", "3mo"), ("^VXN", "1d", "3mo")]   # recent daily bars extend the long history already in the dashboard
def get_yf(sym, iv, rng):
    import yfinance as yf
    df = yf.Ticker(sym).history(period=rng, interval=iv, prepost=True, auto_adjust=False, actions=False)
    if df is None or df.empty:
        raise RuntimeError("empty")
    t = [int(x.timestamp()) for x in df.index]
    return {"timestamp": t, "meta": {"exchangeTimezoneName": "America/New_York"},
            "indicators": {"quote": [{k: [None if v != v else float(v) for v in df[c].tolist()] for k, c in
                                      (("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close"), ("volume", "Volume"))}]}}
def get(sym, iv, rng):
    try:
        return get_yf(sym, iv, rng)
    except Exception as e:  # noqa: BLE001
        print("yfinance failed", sym, iv, e, file=sys.stderr)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={iv}&range={rng}&includePrePost=true"
    for a in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.load(r)["chart"]["result"][0]
        except Exception as e:  # noqa: BLE001
            print("retry", sym, iv, e, file=sys.stderr); time.sleep(20 * (a + 1))
    raise SystemExit(f"failed {sym} {iv}")
os.makedirs("out", exist_ok=True)
for sym, iv, rng in JOBS:
    r = get(sym, iv, rng); q = r["indicators"]["quote"][0]
    out = {"symbol": sym, "interval": iv, "range": rng, "tz": r["meta"].get("exchangeTimezoneName"), "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "t": r["timestamp"], "o": q["open"], "h": q["high"], "l": q["low"], "c": q["close"], "v": q["volume"]}
    fn = f"out/intraday_{sym.replace('=F','').replace('^','')}_{iv}.json"
    json.dump(out, open(fn, "w")); print(fn, len(out["t"]))
