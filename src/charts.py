"""Gráficos (matplotlib, 300 DPI) en output/charts/.

1. Tasas oficiales BCV: evolución histórica (si hay >= 2 lecturas guardadas en
   .state/fx_history.json) o barras de la lectura actual con su variación.
2. Distribución de noticias por región (orden Venezuela → Mundo → Cripto) y categoría.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # sin GUI: Windows y ubuntu-latest
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from src.models import CATEGORY_LABELS, REGION_LABELS, REGION_ORDER, NewsItem  # noqa: E402

log = logging.getLogger(__name__)

DPI = 300
COLORS = {"venezuela": "#C8102E", "world": "#1F4E79", "crypto": "#F2A900"}
CATEGORY_COLORS = {
    "fiscal_tax": "#8E44AD",
    "monetary": "#2E86C1",
    "bcv": "#C0392B",
    "bvc": "#27AE60",
    "macro": "#7F8C8D",
    "crypto_core": "#F39C12",
}


def _style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.25,
        }
    )


def fx_chart(
    fx_rates: dict[str, Any], history: list[dict[str, Any]], out_dir: Path, tag: str
) -> Path | None:
    usd_hist = [
        (datetime.fromisoformat(h["ts"]), h["USD"])
        for h in history
        if isinstance(h.get("USD"), (int, float)) and h.get("ts")
    ]
    path = out_dir / f"bcv_tasas_{tag}.png"

    if len(usd_hist) >= 2:
        fig, ax = plt.subplots(figsize=(8, 3.8))
        xs, ys = zip(*usd_hist[-60:])
        ax.plot(xs, ys, color=COLORS["venezuela"], marker="o", markersize=3, linewidth=1.6, label="USD")
        eur = [
            (datetime.fromisoformat(h["ts"]), h["EUR"])
            for h in history[-60:]
            if isinstance(h.get("EUR"), (int, float))
        ]
        if len(eur) >= 2:
            ex, ey = zip(*eur)
            ax.plot(ex, ey, color=COLORS["world"], marker="o", markersize=3, linewidth=1.2, label="EUR")
        first, last = ys[0], ys[-1]
        var = (last / first - 1) * 100 if first else 0.0
        ax.set_title(f"Tasa oficial BCV (Bs por divisa) · Var. USD en el período: {var:+.2f}%", loc="left")
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d-%b"))
        ax.legend(frameon=False)
        ax.annotate(f"{last:,.2f}", (xs[-1], last), textcoords="offset points", xytext=(4, 4), fontsize=8)
    elif any(isinstance(fx_rates.get(c), (int, float)) for c in ("USD", "EUR")):
        codes = [c for c in ("USD", "EUR", "CNY", "TRY", "RUB") if isinstance(fx_rates.get(c), (int, float))]
        values = [fx_rates[c] for c in codes]
        fig, ax = plt.subplots(figsize=(8, 3.8))
        bars = ax.bar(codes, values, color=[COLORS["venezuela"]] + [COLORS["world"]] * (len(codes) - 1))
        for b, v in zip(bars, values):
            ax.annotate(f"{v:,.2f}", (b.get_x() + b.get_width() / 2, v), ha="center", va="bottom", fontsize=8)
        fecha = fx_rates.get("fecha_valor", "")
        ax.set_title(f"Tasas oficiales BCV (Bs por unidad) {('· ' + fecha) if fecha else ''}", loc="left")
        ax.set_yscale("log")
        ax.set_ylabel("Bs (escala log)")
    else:
        return None

    fig.tight_layout()
    fig.savefig(path, dpi=DPI, bbox_inches="tight", pad_inches=0.15)
    plt.close(fig)
    return path


def distribution_chart(items: list[NewsItem], out_dir: Path, tag: str) -> Path | None:
    if not items:
        return None
    path = out_dir / f"distribucion_noticias_{tag}.png"
    counts = Counter((i.region, i.category) for i in items)
    regions = list(REGION_ORDER)
    labels = [REGION_LABELS[r] for r in regions]

    fig, ax = plt.subplots(figsize=(8, 3.6))
    left = [0] * len(regions)
    for cat, color in CATEGORY_COLORS.items():
        widths = [counts.get((r, cat), 0) for r in regions]
        if not any(widths):
            continue
        ax.barh(labels, widths, left=left, color=color, label=CATEGORY_LABELS[cat])
        left = [a + b for a, b in zip(left, widths)]
    for y, total in enumerate(left):
        ax.annotate(str(total), (total, y), xytext=(4, 0), textcoords="offset points", va="center", fontsize=8)
    ax.invert_yaxis()  # Venezuela arriba
    ax.set_xlabel("Número de noticias")
    ax.set_title("Distribución de noticias por región y categoría", loc="left")
    ax.legend(frameon=False, fontsize=7, loc="lower right")
    fig.tight_layout()
    fig.savefig(path, dpi=DPI, bbox_inches="tight", pad_inches=0.15)
    plt.close(fig)
    return path


def build_charts(
    items: list[NewsItem],
    fx_rates: dict[str, Any],
    fx_history: list[dict[str, Any]],
    out_dir: Path,
    tag: str,
) -> tuple[list[Path], list[str]]:
    """Devuelve (rutas, warnings). Nunca lanza."""
    out_dir.mkdir(parents=True, exist_ok=True)
    _style()
    paths: list[Path] = []
    warnings: list[str] = []
    for name, fn in (
        ("tasas BCV", lambda: fx_chart(fx_rates, fx_history, out_dir, tag)),
        ("distribución", lambda: distribution_chart(items, out_dir, tag)),
    ):
        try:
            p = fn()
            if p:
                paths.append(p)
        except Exception as exc:  # noqa: BLE001
            plt.close("all")
            warnings.append(f"Gráficos: no se pudo generar '{name}' ({type(exc).__name__}: {exc}).")
            log.exception("Error generando gráfico %s", name)
    return paths, warnings
