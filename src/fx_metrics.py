"""Historial persistente y métricas acumuladas (prev, MTD, YTD) del BCV.

Guarda una lectura por fecha en `data/bcv_history.json` (versionado en git)
con el formato: {"date": "YYYY-MM-DD", "usd": float, "eur": float|None, "eur_date_ref": str|None}.
Si falta una fecha base para MTD o YTD, devuelve None (nunca inventa datos).
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

NA_TEXT = "N/D (sin base)"


def load_bcv_history(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        valid = [r for r in data if isinstance(r, dict) and isinstance(r.get("date"), str)]
        return sorted(valid, key=lambda r: r["date"])
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []


def save_bcv_history(path: Path, history: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(history, key=lambda r: r["date"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def upsert_bcv_reading(
    history: list[dict[str, Any]],
    ref_date: str,
    fx_rates: dict[str, Any],
) -> list[dict[str, Any]]:
    """Inserta o actualiza la lectura de `ref_date` sin duplicar fechas."""
    usd = fx_rates.get("USD")
    eur = fx_rates.get("EUR")
    if not isinstance(usd, (int, float)) and not isinstance(eur, (int, float)):
        return list(history)

    record = {
        "date": ref_date,
        "usd": round(float(usd), 4) if isinstance(usd, (int, float)) else None,
        "eur": round(float(eur), 4) if isinstance(eur, (int, float)) else None,
        "eur_date_ref": fx_rates.get("fecha_valor") or None,
    }
    by_date = {r["date"]: dict(r) for r in history if isinstance(r.get("date"), str)}
    prev = by_date.get(ref_date, {})
    for k in ("usd", "eur", "eur_date_ref"):
        if record[k] is None and prev.get(k) is not None:
            record[k] = prev[k]
    by_date[ref_date] = record
    return sorted(by_date.values(), key=lambda r: r["date"])


def _calc_var(current: float | None, base_rec: dict[str, Any] | None, field: str) -> dict[str, Any] | None:
    if not isinstance(current, (int, float)) or not base_rec:
        return None
    base_val = base_rec.get(field)
    if not isinstance(base_val, (int, float)) or base_val == 0:
        return None
    diff = current - float(base_val)
    pct = (diff / float(base_val)) * 100.0
    return {
        "abs": round(diff, 4),
        "pct": round(pct, 2),
        "base_date": base_rec["date"],
        "base_value": round(float(base_val), 4),
    }


def _find_base_record(
    records: list[dict[str, Any]],
    field: str,
    ref_date: str,
    period_start: str,
) -> dict[str, Any] | None:
    """Busca cierre previo al período (`date < period_start`) o primera lectura del período (`< ref_date`)."""
    with_val = [
        r for r in records
        if isinstance(r.get("date"), str)
        and r["date"] < ref_date
        and isinstance(r.get(field), (int, float))
        and r[field] > 0
    ]
    if not with_val:
        return None
    prior_close = [r for r in with_val if r["date"] < period_start]
    if prior_close:
        return prior_close[-1]  # cierre del mes/año anterior
    in_period = [r for r in with_val if period_start <= r["date"] < ref_date]
    return in_period[0] if in_period else None


def compute_fx_metrics(
    history: list[dict[str, Any]],
    fx_rates: dict[str, Any],
    ref_date: str | date | datetime,
) -> dict[str, Any]:
    """Calcula variaciones prev, MTD y YTD para USD y EUR."""
    if isinstance(ref_date, datetime):
        ref_str = ref_date.strftime("%Y-%m-%d")
    elif isinstance(ref_date, date):
        ref_str = ref_date.isoformat()
    else:
        ref_str = str(ref_date)[:10]

    month_start = f"{ref_str[:7]}-01"
    year_start = f"{ref_str[:4]}-01-01"
    ordered = sorted(history, key=lambda r: r.get("date", ""))

    metrics: dict[str, Any] = {"ref_date": ref_str}
    for code, field in (("USD", "usd"), ("EUR", "eur")):
        cur = fx_rates.get(code)
        cur_val = float(cur) if isinstance(cur, (int, float)) else None
        prev_candidates = [
            r for r in ordered
            if isinstance(r.get("date"), str) and r["date"] < ref_str and isinstance(r.get(field), (int, float))
        ]
        prev_rec = prev_candidates[-1] if prev_candidates else None
        mtd_rec = _find_base_record(ordered, field, ref_str, month_start)
        ytd_rec = _find_base_record(ordered, field, ref_str, year_start)
        metrics[code] = {
            "current": round(cur_val, 4) if cur_val is not None else None,
            "prev": _calc_var(cur_val, prev_rec, field),
            "mtd": _calc_var(cur_val, mtd_rec, field),
            "ytd": _calc_var(cur_val, ytd_rec, field),
        }
    return metrics


def format_var(var: dict[str, Any] | None, include_abs: bool = True) -> str:
    if not var:
        return NA_TEXT
    if include_abs:
        return f"{var['pct']:+.2f}% ({var['abs']:+.4f} Bs; base {var['base_date']})"
    return f"{var['pct']:+.2f}% (base {var['base_date']})"
