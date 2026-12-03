"""yfinance. Dev and private backfill only: never feed this into a members page."""
from __future__ import annotations

import time
from datetime import date, timedelta

import pandas as pd


def yahoo_symbol(ticker: str) -> str:
    return ticker.replace(".", "-")


class YFinanceProvider:
    name = "yfinance"

    def __init__(self, chunk: int = 50, pause_s: float = 2.0):
        self.chunk = chunk
        self.pause_s = pause_s

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        import yfinance as yf  # optional dependency

        frames = []
        for i in range(0, len(tickers), self.chunk):
            part = tickers[i:i + self.chunk]
            sym = {yahoo_symbol(t): t for t in part}
            for attempt in range(4):
                try:
                    df = yf.download(list(sym), start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                                     auto_adjust=False, actions=False, progress=False, group_by="column",
                                     threads=False)
                    break
                except Exception as exc:  # yfinance surfaces 429 as generic errors
                    if attempt == 3:
                        raise
                    time.sleep(self.pause_s * (2 ** attempt) * 5)
            # "Close" from Yahoo is split-adjusted (not dividend-adjusted), matching the spec.
            close = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": part[0]})
            close = close.rename(columns=sym)
            close.index = [ts.date() for ts in close.index]
            frames.append(close)
            time.sleep(self.pause_s)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, axis=1).reindex(columns=tickers).sort_index()
