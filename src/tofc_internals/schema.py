"""JSON schema (v1) for internals_latest.json, plus checks a schema cannot express."""
from __future__ import annotations

from datetime import date

import jsonschema

from .calendar import is_session
from .constituents import ROW_ORDER, SECTOR_ETFS

ROTATION_NOTE = "Open relative-strength approximation, not an official Relative Rotation Graph."
UNIVERSE_NOTE = "Current constituents applied historically."

_num_or_null = {"type": ["number", "null"]}
_date = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
_rows = {"type": "object", "required": ROW_ORDER, "additionalProperties": {"type": "array", "items": _num_or_null}}

SCHEMA_V1: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "TOFC Internals v1",
    "type": "object",
    "required": ["meta", "sessions", "benchmarks", "breadth", "rotation", "net_premium"],
    "properties": {
        "meta": {
            "type": "object",
            "required": ["product", "schema_version", "as_of_session", "as_of_et", "timezone", "calendar",
                         "sma_windows", "rotation_method", "rotation_benchmark", "rotation_trail_sessions",
                         "rotation_note", "universe_note", "price_source", "license_tier",
                         "may_display_raw_prices", "universes", "windows"],
            "properties": {
                "product": {"const": "TOFC Internals"},
                "schema_version": {"const": 1},
                "as_of_session": _date,
                "as_of_et": {"type": "string"},
                "timezone": {"const": "America/New_York"},
                "calendar": {"const": "NYSE"},
                "sma_windows": {"const": [20, 50]},
                "rotation_method": {"const": "open_zscore_approx_v1"},
                "rotation_benchmark": {"enum": ["SPY", "QQQ"]},
                "rotation_trail_sessions": {"const": 10},
                "rotation_note": {"const": ROTATION_NOTE},
                "universe_note": {"const": UNIVERSE_NOTE},
                "price_source": {"type": "string"},
                "license_tier": {"enum": ["dev", "internal", "display"]},
                "may_display_raw_prices": {"type": "boolean"},
                "universes": {
                    "type": "object", "required": ["sp500", "ndx"],
                    "additionalProperties": {
                        "type": "object", "required": ["count", "retrieved", "source"],
                        "properties": {"count": {"type": "integer", "minimum": 1}},
                    },
                },
                "windows": {
                    "type": "object", "required": ["3M", "6M", "1Y"],
                    "additionalProperties": {"type": "object", "required": ["start", "start_index"],
                                             "properties": {"start": _date,
                                                            "start_index": {"type": "integer", "minimum": 0}}},
                },
            },
        },
        "sessions": {"type": "array", "minItems": 1, "items": _date},
        "benchmarks": {
            "type": "object", "required": ["QQQ", "SPY"],
            "additionalProperties": {
                "type": "array",
                "items": {
                    "type": "object", "required": ["date"],
                    "properties": {"date": _date, "adj_close": _num_or_null, "rebased_3m": _num_or_null,
                                   "rebased_6m": _num_or_null, "rebased_1y": _num_or_null},
                },
            },
        },
        "breadth": {
            "type": "object",
            "required": ["sma20", "sma50", "coverage20", "coverage50", "valid20", "valid50", "size"],
            "properties": {
                "sma20": _rows, "sma50": _rows, "coverage20": _rows, "coverage50": _rows,
                "valid20": _rows, "valid50": _rows,
                "size": {"type": "object", "required": ROW_ORDER,
                         "additionalProperties": {"type": "integer", "minimum": 1}},
            },
        },
        "rotation": {
            "type": "object", "required": ["benchmark", "series"],
            "properties": {
                "benchmark": {"enum": ["SPY", "QQQ"]},
                "series": {"$ref": "#/$defs/rotSeries"},
                "alt": {"type": "object", "additionalProperties": {"$ref": "#/$defs/rotSeries"}},
            },
        },
        "net_premium": {"type": "null", "description": "v2 placeholder: net options premium panel"},
    },
    "$defs": {
        "rotSeries": {
            "type": "object", "required": SECTOR_ETFS,
            "additionalProperties": {
                "type": "array",
                "items": {"type": "object", "required": ["date", "strength", "momentum"],
                          "properties": {"date": _date, "strength": _num_or_null, "momentum": _num_or_null}},
            },
        }
    },
}


class SchemaError(ValueError):
    pass


def validate(doc: dict) -> None:
    """Raise SchemaError on anything the front end could trip over."""
    try:
        jsonschema.validate(doc, SCHEMA_V1)
    except jsonschema.ValidationError as exc:
        raise SchemaError(f"schema: {exc.message} at {'/'.join(map(str, exc.absolute_path))}") from exc

    sess = doc["sessions"]
    n = len(sess)
    if sess != sorted(set(sess)):
        raise SchemaError("sessions must be strictly increasing")
    if doc["meta"]["as_of_session"] != sess[-1]:
        raise SchemaError("as_of_session must be the last session")
    if not is_session(date.fromisoformat(doc["meta"]["as_of_session"])):
        raise SchemaError("as_of_session is not an NYSE session")
    for key in ("sma20", "sma50", "coverage20", "coverage50", "valid20", "valid50"):
        for label, arr in doc["breadth"][key].items():
            if len(arr) != n:
                raise SchemaError(f"breadth.{key}.{label} has {len(arr)} values, expected {n}")
    for key in ("sma20", "sma50"):
        for label, arr in doc["breadth"][key].items():
            for v in arr:
                if v is not None and (v < 0 or v > 100 or round(v, 1) != v):
                    raise SchemaError(f"breadth.{key}.{label} value {v} not 0-100 with one decimal")
    for name, arr in doc["benchmarks"].items():
        if [p["date"] for p in arr] != sess:
            raise SchemaError(f"benchmarks.{name} dates are not aligned with sessions")
        if not doc["meta"]["may_display_raw_prices"] and any(p.get("adj_close") for p in arr):
            raise SchemaError(f"benchmarks.{name} carries raw prices but may_display_raw_prices is false")
    series_sets = [doc["rotation"]["series"]] + list((doc["rotation"].get("alt") or {}).values())
    for series in series_sets:
        for etf, arr in series.items():
            if [p["date"] for p in arr] != sess:
                raise SchemaError(f"rotation.{etf} dates are not aligned with sessions")
    for key, w in doc["meta"]["windows"].items():
        if not 0 <= w["start_index"] < n or sess[w["start_index"]] != w["start"]:
            raise SchemaError(f"window {key} start is inconsistent")
