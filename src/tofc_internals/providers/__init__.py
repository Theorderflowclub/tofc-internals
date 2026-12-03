"""Pluggable daily price providers.

Every provider returns split-adjusted daily closes as a DataFrame indexed by
session date (datetime.date) with one column per ticker. Missing values are NaN.
"""
from __future__ import annotations

import os
from datetime import date
from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class PriceProvider(Protocol):
    name: str

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame: ...


class ProviderConfigError(RuntimeError):
    pass


def provider_from_env(env: dict | None = None) -> PriceProvider:
    env = dict(os.environ if env is None else env)
    kind = (env.get("PRICE_PROVIDER") or "yfinance").strip().lower()
    if kind == "fixture":
        from .fixture import FixtureProvider
        return FixtureProvider()
    if kind == "yfinance":
        from .yfinance_provider import YFinanceProvider
        return YFinanceProvider()
    if kind == "tiingo":
        key = env.get("TIINGO_API_KEY")
        if not key:
            raise ProviderConfigError("PRICE_PROVIDER=tiingo needs TIINGO_API_KEY")
        from .tiingo import TiingoProvider
        return TiingoProvider(key)
    if kind == "massive":
        key = env.get("MASSIVE_API_KEY") or env.get("POLYGON_API_KEY")
        if not key:
            raise ProviderConfigError("PRICE_PROVIDER=massive needs MASSIVE_API_KEY or POLYGON_API_KEY")
        from .massive import MassiveProvider
        return MassiveProvider(key, base=env.get("MASSIVE_BASE_URL"))
    raise ProviderConfigError(f"Unknown PRICE_PROVIDER: {kind}")
