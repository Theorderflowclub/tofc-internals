"""Index universes: S&P 500 by GICS sector, and the Nasdaq-100.

Current constituents are applied historically (no point-in-time membership).
Snapshots are stored with a date stamp in data/constituents/.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger("tofc_internals")

SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
NDX_WIKI = "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"
SSGA_XLSX = ("https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/"
             "holdings-daily-us-en-{t}.xlsx")
UA = {"User-Agent": "TOFC-Internals/1.0 (daily breadth job; contact via theorderflowclub.com)"}

NDX_LABEL = "Nasdaq-100"

# (UI label, Select Sector SPDR ETF, official GICS sector name). Order = UI row order.
SECTORS: list[tuple[str, str, str]] = [
    ("Technology", "XLK", "Information Technology"),
    ("Comm. Services", "XLC", "Communication Services"),
    ("Cons. Discretionary", "XLY", "Consumer Discretionary"),
    ("Industrials", "XLI", "Industrials"),
    ("Materials", "XLB", "Materials"),
    ("Energy", "XLE", "Energy"),
    ("Financials", "XLF", "Financials"),
    ("Real Estate", "XLRE", "Real Estate"),
    ("Health Care", "XLV", "Health Care"),
    ("Cons. Staples", "XLP", "Consumer Staples"),
    ("Utilities", "XLU", "Utilities"),
]
GICS_TO_LABEL = {g: label for label, _, g in SECTORS}
LABEL_TO_ETF = {label: etf for label, etf, _ in SECTORS}
ETF_TO_LABEL = {etf: label for label, etf, _ in SECTORS}
ROW_ORDER = [NDX_LABEL] + [label for label, _, _ in SECTORS]
SECTOR_ETFS = [etf for _, etf, _ in SECTORS]
BENCHMARKS = ["SPY", "QQQ"]


def normalize_ticker(raw: str) -> str:
    """Canonical form uses a dot for share classes (BRK.B). Vendors map from this."""
    return str(raw).strip().upper().replace("-", ".").replace("/", ".")


@dataclass
class Universes:
    members: dict[str, list[str]]           # UI label -> tickers
    retrieved: dict[str, str]               # sp500/ndx -> ISO date
    sources: dict[str, str]
    counts: dict[str, int] = field(default_factory=dict)

    def all_tickers(self) -> list[str]:
        seen: dict[str, None] = {}
        for label in ROW_ORDER:
            for t in self.members.get(label, []):
                seen[t] = None
        return list(seen)

    def meta(self) -> dict:
        return {
            "sp500": {"count": self.counts.get("sp500", 0), "retrieved": self.retrieved.get("sp500"),
                      "source": self.sources.get("sp500")},
            "ndx": {"count": self.counts.get("ndx", 0), "retrieved": self.retrieved.get("ndx"),
                    "source": self.sources.get("ndx")},
        }


def fetch_sp500(http: requests.Session | None = None) -> pd.DataFrame:
    http = http or requests.Session()
    r = http.get(SP500_CSV, headers=UA, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    out = pd.DataFrame({
        "ticker": df["Symbol"].map(normalize_ticker),
        "name": df.get("Security", df["Symbol"]),
        "gics_sector": df["GICS Sector"].str.strip(),
    })
    unknown = set(out["gics_sector"]) - set(GICS_TO_LABEL)
    if unknown:
        raise ValueError(f"Unexpected GICS sector names: {sorted(unknown)}")
    if len(out) < 480:
        raise ValueError(f"S&P 500 list looks incomplete: {len(out)} rows")
    return out


def parse_ndx_html(html: str) -> pd.DataFrame:
    tables = pd.read_html(io.StringIO(html), attrs={"id": "constituents"})
    if not tables:
        raise ValueError("Nasdaq-100 constituents table not found")
    t = tables[0]
    col = next(c for c in t.columns if str(c).strip().lower() in ("ticker", "symbol"))
    name_col = next((c for c in t.columns if str(c).strip().lower() in ("company", "security")), col)
    out = pd.DataFrame({"ticker": t[col].map(normalize_ticker), "name": t[name_col]})
    if not 95 <= len(out) <= 110:
        raise ValueError(f"Nasdaq-100 list looks wrong: {len(out)} rows")
    return out


def fetch_ndx(http: requests.Session | None = None) -> pd.DataFrame:
    http = http or requests.Session()
    r = http.get(NDX_WIKI, headers=UA, timeout=30)
    r.raise_for_status()
    return parse_ndx_html(r.text)


def _latest_snapshot(folder: Path, prefix: str) -> tuple[pd.DataFrame, str] | None:
    files = sorted(folder.glob(f"{prefix}_*.csv"))
    if not files:
        return None
    f = files[-1]
    return pd.read_csv(f), f.stem.split("_", 1)[1]


def load_universes(folder: Path | str, today: date, refresh_days: int = 7, allow_network: bool = True) -> Universes:
    """Weekly refresh with snapshot fallback. Never fails if a usable snapshot exists."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    frames: dict[str, tuple[pd.DataFrame, str]] = {}
    for key, fetch in (("sp500", fetch_sp500), ("ndx", fetch_ndx)):
        snap = _latest_snapshot(folder, key)
        fresh_enough = snap and date.fromisoformat(snap[1]) >= today - timedelta(days=refresh_days)
        if allow_network and not fresh_enough:
            try:
                df = fetch()
                df.to_csv(folder / f"{key}_{today.isoformat()}.csv", index=False)
                snap = (df, today.isoformat())
                log.info("refreshed %s constituents: %d names", key, len(df))
            except Exception as exc:
                log.warning("could not refresh %s constituents (%s); using last snapshot", key, type(exc).__name__)
        if not snap:
            raise RuntimeError(f"No {key} constituents available (no snapshot and refresh failed)")
        frames[key] = snap
    return build_universes(frames["sp500"][0], frames["ndx"][0],
                           {"sp500": frames["sp500"][1], "ndx": frames["ndx"][1]},
                           {"sp500": "datasets/s-and-p-500-companies", "ndx": "wikipedia-ndx"})


def build_universes(sp: pd.DataFrame, ndx: pd.DataFrame, retrieved: dict, sources: dict) -> Universes:
    members: dict[str, list[str]] = {NDX_LABEL: sorted(set(ndx["ticker"].map(normalize_ticker)))}
    for label, _, gics in SECTORS:
        members[label] = sorted(set(sp.loc[sp["gics_sector"] == gics, "ticker"].map(normalize_ticker)))
    counts = {"sp500": int(sp["ticker"].nunique()), "ndx": len(members[NDX_LABEL])}
    return Universes(members=members, retrieved=retrieved, sources=sources, counts=counts)


def ssga_drift_report(universes: Universes, http: requests.Session | None = None) -> dict[str, dict]:
    """Optional, non-blocking: compare SPDR holdings with our GICS buckets."""
    http = http or requests.Session()
    report: dict[str, dict] = {}
    for label, etf, _ in SECTORS:
        try:
            r = http.get(SSGA_XLSX.format(t=etf.lower()), headers=UA, timeout=30, allow_redirects=True)
            r.raise_for_status()
            df = pd.read_excel(io.BytesIO(r.content), skiprows=4)
            held = {normalize_ticker(t) for t in df["Ticker"].dropna() if str(t).strip() and str(t) != "-"}
            ours = set(universes.members[label])
            report[etf] = {"only_etf": sorted(held - ours)[:20], "only_ours": sorted(ours - held)[:20]}
        except Exception as exc:
            report[etf] = {"error": type(exc).__name__}
    return report


def fixture_universes(as_of: date) -> Universes:
    """Deterministic synthetic universe with realistic sector sizes (no network)."""
    sizes = {"Technology": 69, "Comm. Services": 23, "Cons. Discretionary": 50, "Industrials": 78,
             "Materials": 26, "Energy": 22, "Financials": 73, "Real Estate": 31, "Health Care": 60,
             "Cons. Staples": 37, "Utilities": 31}
    code = {"Technology": "TK", "Comm. Services": "CM", "Cons. Discretionary": "DS", "Industrials": "IN",
            "Materials": "MT", "Energy": "EN", "Financials": "FN", "Real Estate": "RE", "Health Care": "HC",
            "Cons. Staples": "ST", "Utilities": "UT"}
    rows = []
    for label, _, gics in SECTORS:
        for i in range(sizes[label]):
            rows.append({"ticker": f"{code[label]}{i + 1:02d}", "name": f"{label} sample {i + 1}", "gics_sector": gics})
    sp = pd.DataFrame(rows)
    ndx_pick = {"Technology": 40, "Comm. Services": 14, "Cons. Discretionary": 14, "Health Care": 12,
                "Industrials": 8, "Cons. Staples": 6, "Utilities": 3, "Materials": 1}
    nd = [f"{code[k]}{i + 1:02d}" for k, n in ndx_pick.items() for i in range(n)] + ["NQX01", "NQX02", "NQX03"]
    ndx = pd.DataFrame({"ticker": nd, "name": nd})
    iso = as_of.isoformat()
    return build_universes(sp, ndx, {"sp500": iso, "ndx": iso}, {"sp500": "fixture", "ndx": "fixture"})
