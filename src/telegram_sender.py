"""Envío a Telegram (Bot API): sendMessage jerarquizado + sendDocument con el PDF.

Si `dry_run` está activo o faltan TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID,
imprime en consola lo que enviaría y retorna sin fallar.
"""
from __future__ import annotations

import html
import logging
import os
from pathlib import Path

import requests

from src import fx_metrics
from src.models import REGION_LABELS, VENEZUELA_KEY_LABELS, VENEZUELA_KEYS, DigestPayload

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
MAX_LEN = 4000  # límite real 4096
TIMEOUT = 30


def _e(text: object) -> str:
    return html.escape(str(text), quote=False)


def format_message(payload: DigestPayload) -> str:
    s = payload.ai_summary
    ts = payload.run_timestamp_vet
    lines: list[str] = [
        f"<b>📊 MACRO VENEZUELA MONITOR · {payload.run_slot}</b>",
        f"<i>{ts:%d/%m/%Y %H:%M} VET · resumen {'IA' if s.mode == 'llm' else 'extractivo'}</i>",
    ]
    fx = payload.fx_rates
    if isinstance(fx.get("USD"), (int, float)):
        fx_line = f"💵 BCV: <b>{fx['USD']:,.4f}</b> Bs/USD"
        if isinstance(fx.get("USD_var_pct"), (int, float)):
            fx_line += f" ({fx['USD_var_pct']:+.2f}%)"
        if isinstance(fx.get("EUR"), (int, float)):
            fx_line += f" · {fx['EUR']:,.4f} Bs/EUR"
        lines.append(fx_line)

    metrics = payload.fx_metrics or {}
    m_parts = []
    for code in ("USD", "EUR"):
        cm_data = metrics.get(code)
        if cm_data and cm_data.get("current") is not None:
            mtd = fx_metrics.format_var(cm_data.get("mtd"), include_abs=False)
            ytd = fx_metrics.format_var(cm_data.get("ytd"), include_abs=False)
            m_parts.append(f"{code}: MTD {mtd} | YTD {ytd}")
    if m_parts:
        lines.append(f"📈 {_e(' · '.join(m_parts))}")
    if isinstance(fx.get("USDT_VES"), (int, float)):
        p2p_line = f"💱 Binance P2P: <b>{fx['USDT_VES']:,.4f}</b> Bs/USDT"
        if isinstance(fx.get("USDT_BCV_gap_pct"), (int, float)):
            p2p_line += f" (brecha vs BCV: <b>{fx['USDT_BCV_gap_pct']:+.2f}%</b>)"
        lines.append(p2p_line)

    if s.titulares_prioritarios:
        lines += ["", "<b>🔺 Titulares prioritarios</b>"]
        lines += [f"• {_e(t)}" for t in s.titulares_prioritarios]

    # 1. VENEZUELA
    lines += ["", f"<b>🇻🇪 {_e(REGION_LABELS['venezuela'])}</b>"]
    any_ve = False
    for key in VENEZUELA_KEYS:
        bullets = s.venezuela_intensivo.get(key, [])
        if bullets:
            any_ve = True
            lines.append(f"<u>{_e(VENEZUELA_KEY_LABELS[key])}</u>")
            lines += [f"• {_e(b)}" for b in bullets]
    if not any_ve:
        lines.append("• Sin novedades relevantes.")

    # 2. MUNDO
    lines += ["", f"<b>🌎 {_e(REGION_LABELS['world'])}</b>"]
    lines += [f"• {_e(b)}" for b in s.mundo_resumen] or ["• Sin novedades relevantes."]

    # 3. CRIPTO
    lines += ["", f"<b>₿ {_e(REGION_LABELS['crypto'])}</b>"]
    lines += [f"• {_e(b)}" for b in s.cripto_clave] or ["• Sin eventos de alto impacto."]

    if payload.warnings:
        lines += ["", f"<i>⚠️ {len(payload.warnings)} aviso(s) del pipeline; ver anexo del PDF.</i>"]
    return "\n".join(lines)


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Divide por líneas respetando el límite de Telegram."""
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # línea gigante (poco probable)
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def _print_preview(message: str, pdf_path: Path | None, reason: str) -> None:
    bar = "=" * 72
    print(f"\n{bar}\n[TELEGRAM · NO ENVIADO: {reason}]\n{bar}")
    print(message)
    print(f"{bar}\nsendDocument -> {pdf_path if pdf_path else '(sin PDF)'}\n{bar}\n")


def send_digest(payload: DigestPayload, dry_run: bool = False) -> list[str]:
    """Envía el resumen y el PDF. Devuelve warnings; nunca lanza."""
    warnings: list[str] = []
    message = format_message(payload)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if dry_run:
        _print_preview(message, payload.pdf_path, "--dry-run")
        return warnings
    if not token or not chat_id:
        _print_preview(message, payload.pdf_path, "faltan TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")
        warnings.append("Telegram: faltan credenciales; se imprimió el mensaje en consola.")
        return warnings

    try:
        for chunk in split_message(message):
            r = requests.post(
                API.format(token=token, method="sendMessage"),
                data={
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": "true",
                },
                timeout=TIMEOUT,
            )
            if not r.ok:
                warnings.append(f"Telegram sendMessage HTTP {r.status_code}: {r.text[:150]}")
                break
    except requests.RequestException as exc:
        warnings.append(f"Telegram sendMessage falló ({type(exc).__name__}).")

    if payload.pdf_path and Path(payload.pdf_path).exists():
        try:
            with open(payload.pdf_path, "rb") as fh:
                r = requests.post(
                    API.format(token=token, method="sendDocument"),
                    data={
                        "chat_id": chat_id,
                        "caption": f"Reporte macro {payload.run_timestamp_vet:%d/%m/%Y} · {payload.run_slot}",
                    },
                    files={"document": (Path(payload.pdf_path).name, fh, "application/pdf")},
                    timeout=TIMEOUT * 2,
                )
            if not r.ok:
                warnings.append(f"Telegram sendDocument HTTP {r.status_code}: {r.text[:150]}")
        except (OSError, requests.RequestException) as exc:
            warnings.append(f"Telegram sendDocument falló ({type(exc).__name__}).")
    for w in warnings:
        log.warning(w)
    return warnings
