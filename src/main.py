"""Orquestador del pipeline macro-venezuela-monitor.

Uso:
    python -m src.main [--slot AM|PM] [--dry-run] [--no-llm] [--ignore-seen]

Flujo: scrapers (en paralelo, tolerantes a fallos) → filtro/dedupe → resumen
(IA o extractivo) → gráficos → PDF → Telegram → persistencia de estado.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from src import ai_summary, charts, fx_metrics, pdf_builder, telegram_sender, translator
from src.models import REGION_ORDER, DigestPayload, NewsItem, ScrapeResult, normalize_text
from src.scrapers import (
    bcv,
    banca_negocios,
    binance_p2p,
    bloomberg,
    bvc,
    crypto,
    is_recent,
    reuters,
)

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / ".state"
SEEN_FILE = STATE_DIR / "seen_hashes.json"
FX_HISTORY_FILE = STATE_DIR / "fx_history.json"
TRANSLATIONS_FILE = STATE_DIR / "translations.json"
BCV_HISTORY_FILE = ROOT / "data" / "bcv_history.json"
OUTPUT_DIR = ROOT / "output"
CHARTS_DIR = OUTPUT_DIR / "charts"

VET = ZoneInfo("America/Caracas")
SEEN_RETENTION_DAYS = 21
FX_HISTORY_MAX = 120
REGION_CAPS = {"venezuela": 40, "world": 15, "crypto": 8}

SCRAPERS: dict[str, Callable[[], ScrapeResult]] = {
    "BCV": bcv.fetch,
    "BVC": bvc.fetch,
    "Binance P2P": binance_p2p.fetch,
    "Banca y Negocios": banca_negocios.fetch,
    "Bloomberg": bloomberg.fetch,
    "Reuters": reuters.fetch,
    "Cripto": crypto.fetch,
}

log = logging.getLogger("macro_monitor")


# --------------------------------------------------------------------------- #
# Estado (.state/)
# --------------------------------------------------------------------------- #
def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("Estado corrupto en %s (%s); se reinicia.", path.name, exc)
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load_seen() -> dict[str, str]:
    """{hash_id: iso_timestamp_primera_vez}. Acepta formato legado (lista)."""
    data = _read_json(SEEN_FILE, {})
    if isinstance(data, list):
        now = datetime.now(timezone.utc).isoformat()
        return {h: now for h in data}
    return data if isinstance(data, dict) else {}


def save_seen(seen: dict[str, str]) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEEN_RETENTION_DAYS)
    pruned = {}
    for h, ts in seen.items():
        try:
            if datetime.fromisoformat(ts) >= cutoff:
                pruned[h] = ts
        except (TypeError, ValueError):
            continue
    _write_json(SEEN_FILE, pruned)


def update_fx_history(fx_rates: dict[str, Any], now_vet: datetime, persist: bool) -> list[dict[str, Any]]:
    """Agrega la lectura actual (si cambió) y calcula la variación vs. la previa."""
    history: list[dict[str, Any]] = _read_json(FX_HISTORY_FILE, [])
    if not isinstance(history, list):
        history = []
    numeric = {k: v for k, v in fx_rates.items() if isinstance(v, (int, float))}
    if not numeric:
        return history
    last = history[-1] if history else None
    if last:
        for code, value in numeric.items():
            prev = last.get(code)
            if isinstance(prev, (int, float)) and prev:
                fx_rates[f"{code}_var_pct"] = round((value / prev - 1) * 100, 4)
    if not last or any(last.get(k) != v for k, v in numeric.items()):
        history.append({"ts": now_vet.isoformat(), **numeric})
    history = history[-FX_HISTORY_MAX:]
    if persist:
        _write_json(FX_HISTORY_FILE, history)
    return history


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def run_scrapers() -> tuple[list[NewsItem], dict[str, Any], dict[str, Any], list[str]]:
    items: list[NewsItem] = []
    fx: dict[str, Any] = {}
    market: dict[str, Any] = {}
    warnings: list[str] = []
    with ThreadPoolExecutor(max_workers=len(SCRAPERS)) as pool:
        futures = {pool.submit(fn): name for name, fn in SCRAPERS.items()}
        for fut in as_completed(futures):
            name = futures[fut]
            try:
                res: ScrapeResult = fut.result()
            except Exception as exc:  # noqa: BLE001 - defensa extra
                warnings.append(f"{name}: scraper abortó ({type(exc).__name__}: {exc}); lista vacía.")
                continue
            log.info("%-18s %3d noticias · %d avisos", name, len(res.items), len(res.warnings))
            items.extend(res.items)
            fx.update(res.fx_rates)
            market.update(res.market_data)
            warnings.extend(res.warnings)
    return items, fx, market, warnings


def select_items(
    items: list[NewsItem], seen: dict[str, str], ignore_seen: bool
) -> list[NewsItem]:
    best: dict[str, NewsItem] = {}
    for item in items:
        if not is_recent(item.published_at):
            continue
        if not ignore_seen and item.hash_id in seen:
            continue
        prev = best.get(item.hash_id)
        # Ante duplicados, gana mayor relevancia y luego la región prioritaria (Venezuela).
        if prev is None or (item.relevance_score, -REGION_ORDER.index(item.region)) > (
            prev.relevance_score,
            -REGION_ORDER.index(prev.region),
        ):
            best[item.hash_id] = item

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(
        best.values(),
        key=lambda i: (
            REGION_ORDER.index(i.region),
            -i.relevance_score,
            -(i.published_at or epoch).timestamp() if i.published_at else 0,
        ),
    )
    out, counts = [], {r: 0 for r in REGION_ORDER}
    kept_tokens: list[set[str]] = []
    for i in ordered:
        if counts[i.region] >= REGION_CAPS[i.region]:
            continue
        tokens = _tokens(i.title)
        if any(_is_similar_title(tokens, t) for t in kept_tokens):
            continue  # misma noticia replicada por otro medio con titular parecido
        kept_tokens.append(tokens)
        out.append(i)
        counts[i.region] += 1
    return out


NEAR_DUP_THRESHOLD = 0.55
OVERLAP_DUP_THRESHOLD = 0.72
_STOP = {"de", "la", "el", "en", "y", "a", "los", "las", "del", "por", "con", "para", "un", "una",
         "se", "su", "al", "que", "the", "of", "to", "in", "and", "for", "on", "as", "is", "with"}


def _tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", normalize_text(title)) if w not in _STOP and len(w) > 2}


def _is_similar_title(a: set[str], b: set[str]) -> bool:
    if not a or not b:
        return False
    inter = len(a & b)
    if inter / len(a | b) >= NEAR_DUP_THRESHOLD:
        return True
    smaller = min(len(a), len(b))
    return smaller >= 4 and (inter / smaller) >= OVERLAP_DUP_THRESHOLD


def resolve_slot(arg_slot: str | None, now_vet: datetime) -> str:
    if arg_slot:
        return arg_slot.upper()
    return "AM" if now_vet.hour < 14 else "PM"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Macro Venezuela Monitor: digest VE → Mundo → Cripto")
    p.add_argument("--dry-run", action="store_true", help="No envía a Telegram ni persiste estado")
    p.add_argument("--no-llm", action="store_true", help="Fuerza el resumen extractivo local")
    p.add_argument("--slot", choices=["AM", "PM", "am", "pm"], help="Edición (por defecto según hora VET)")
    p.add_argument("--ignore-seen", action="store_true", help="No filtra noticias ya enviadas (pruebas)")
    p.add_argument("-v", "--verbose", action="store_true", help="Logs DEBUG")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Consola UTF-8 en Windows (emojis/acentos del preview de Telegram).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("urllib3", "matplotlib", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    now_vet = datetime.now(VET)
    slot = resolve_slot(args.slot, now_vet)
    persist = not args.dry_run
    tag = f"{now_vet:%Y%m%d}_{slot}"
    log.info(
        "Inicio digest %s (%s VET) dry_run=%s no_llm=%s",
        slot, now_vet.strftime("%Y-%m-%d %H:%M"), args.dry_run, args.no_llm,
    )

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    seen = load_seen()

    raw_items, fx, market, warnings = run_scrapers()
    items = select_items(raw_items, seen, args.ignore_seen)
    log.info(
        "Seleccionadas %d noticias (VE=%d · Mundo=%d · Cripto=%d) de %d brutas",
        len(items),
        *(sum(1 for i in items if i.region == r) for r in REGION_ORDER),
        len(raw_items),
    )
    if not items:
        warnings.append("Sin noticias nuevas tras filtro anti-ruido y deduplicación.")
    else:
        items, w = translator.translate_items(items, TRANSLATIONS_FILE, persist=persist)
        warnings.extend(w)

    fx_history = update_fx_history(fx, now_vet, persist)
    bcv_history = fx_metrics.load_bcv_history(BCV_HISTORY_FILE)
    metrics = fx_metrics.compute_fx_metrics(bcv_history, fx, now_vet)
    if isinstance(fx.get("USDT_VES"), (int, float)) and isinstance(fx.get("USD"), (int, float)) and fx["USD"] > 0:
        gap_abs = round(float(fx["USDT_VES"]) - float(fx["USD"]), 4)
        gap_pct = round((float(fx["USDT_VES"]) / float(fx["USD"]) - 1.0) * 100.0, 2)
        fx["USDT_BCV_gap_abs"] = gap_abs
        fx["USDT_BCV_gap_pct"] = gap_pct
        metrics["USDT_VES"] = {
            "current": fx["USDT_VES"],
            "ads": fx.get("USDT_VES_ads"),
            "gap_abs": gap_abs,
            "gap_pct": gap_pct,
        }
    for code in ("USD", "EUR"):
        prev_m = (metrics.get(code) or {}).get("prev")
        if prev_m and f"{code}_var_pct" not in fx:
            fx[f"{code}_var_pct"] = prev_m["pct"]
    if persist:
        bcv_history = fx_metrics.upsert_bcv_reading(bcv_history, now_vet.strftime("%Y-%m-%d"), fx)
        fx_metrics.save_bcv_history(BCV_HISTORY_FILE, bcv_history)

    use_llm = not args.no_llm
    summary, w = ai_summary.summarize(items, fx, market, slot=slot, use_llm=use_llm)
    warnings.extend(w)

    chart_paths, w = charts.build_charts(items, fx, fx_history, CHARTS_DIR, tag)
    warnings.extend(w)

    payload = DigestPayload(
        run_timestamp_vet=now_vet,
        run_slot=slot,  # type: ignore[arg-type]
        fx_rates=fx,
        items=items,
        ai_summary=summary,
        chart_paths=chart_paths,
        pdf_path=None,
        warnings=warnings,
        market_data=market,
        fx_metrics=metrics,
    )

    try:
        payload.pdf_path = pdf_builder.build_pdf(payload, OUTPUT_DIR)
        log.info("PDF generado: %s", payload.pdf_path)
    except Exception as exc:  # noqa: BLE001 - el mensaje se envía igual
        log.exception("Error generando PDF")
        payload.warnings.append(f"PDF: no se pudo generar ({type(exc).__name__}: {exc}).")

    payload.warnings.extend(telegram_sender.send_digest(payload, dry_run=args.dry_run))

    # Respaldo JSON del payload completo (útil para depurar y auditar).
    _write_json(OUTPUT_DIR / f"digest_{tag}.json", payload.to_dict())

    if persist:
        stamp = datetime.now(timezone.utc).isoformat()
        for i in items:
            seen.setdefault(i.hash_id, stamp)
        save_seen(seen)
    elif not SEEN_FILE.exists():
        _write_json(SEEN_FILE, {})  # garantiza el archivo para el cache de Actions

    log.info("Fin. %d avisos.", len(payload.warnings))
    for w_ in payload.warnings:
        log.info("  · %s", w_)
    return 0


if __name__ == "__main__":
    sys.exit(main())
