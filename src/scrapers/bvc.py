"""Bolsa de Valores de Caracas (BVC): hechos relevantes y mercado.

Intenta extraer el IBC y enlaces de hechos relevantes de la web oficial; si
la estructura cambia o el sitio no responde, recurre a Google News RSS.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from src.models import ScrapeResult, normalize_text
from src.scrapers import (
    CATEGORY_PATTERNS,
    VENEZUELA_MARKERS,
    build_session,
    collect_from_feeds,
    google_news_rss,
    http_get,
    make_item,
)
from src.scrapers.bcv import parse_ve_number

log = logging.getLogger(__name__)

SOURCE = "BVC"
BVC_URL = "https://www.bolsadecaracas.com/"
HINTS = ("hecho", "relevante", "noticia", "comunicado", "resumen-de-mercado")

FEEDS = [
    (
        "BVC (vía Google News)",
        google_news_rss(
            '"Bolsa de Valores de Caracas" OR "Bolsa de Caracas" OR "IBC" acciones OR "hecho relevante" when:3d'
        ),
    ),
]


def _parse_market(html: str) -> dict[str, object]:
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    data: dict[str, object] = {}
    m = re.search(r"\bIBC\b[^0-9\-]{0,40}([\d\.]+,\d+)", text)
    if m:
        val = parse_ve_number(m.group(1))
        if val:
            data["IBC"] = val
    m = re.search(r"\bIBC\b.{0,80}?([+\-]?\d{1,3},\d{1,2})\s?%", text)
    if m:
        data["IBC_var_pct"] = parse_ve_number(m.group(1).replace("+", ""))
        if m.group(1).startswith("-") and data["IBC_var_pct"]:
            data["IBC_var_pct"] = -abs(data["IBC_var_pct"])  # type: ignore[operator]
    return data


def _is_bvc_related(item) -> bool:
    """Evita falsos positivos del agregador (p. ej. IBEX 35, otras bolsas)."""
    t = normalize_text(item.title)
    return bool(CATEGORY_PATTERNS["bvc"].search(t) or VENEZUELA_MARKERS.search(t))


def fetch(max_items: int = 12) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    session = build_session()
    try:
        try:
            html = http_get(BVC_URL, session=session).text
            result.market_data = _parse_market(html)
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                title = a.get_text(" ", strip=True)
                if len(title) < 25 or not any(h in a["href"].lower() for h in HINTS):
                    continue
                item = make_item(
                    source=SOURCE,
                    title=title,
                    url=urljoin(BVC_URL, a["href"]),
                    published_at=None,
                    default_region="venezuela",
                    forced_category="bvc",
                )
                if item and all(i.hash_id != item.hash_id for i in result.items):
                    result.items.append(item)
        except Exception as exc:  # noqa: BLE001
            result.warnings.append(
                f"BVC: web oficial no disponible ({type(exc).__name__}); usando RSS de respaldo."
            )

        extra = collect_from_feeds(
            source=SOURCE,
            feeds=FEEDS,
            default_region="venezuela",
            warnings=result.warnings,
            session=session,
            max_items=max_items,
            strip_suffix=True,
            forced_category="bvc",
            item_filter=_is_bvc_related,
        )
        known = {i.hash_id for i in result.items}
        result.items.extend(i for i in extra if i.hash_id not in known)
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(f"BVC: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("BVC scraper falló")
    result.items = result.items[:max_items]
    return result
