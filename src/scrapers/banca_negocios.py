"""Banca y Negocios: economía, banca, impuestos y SENIAT (Venezuela)."""
from __future__ import annotations

import logging

from src.models import ScrapeResult
from src.scrapers import build_session, collect_from_feeds, google_news_rss

log = logging.getLogger(__name__)

SOURCE = "Banca y Negocios"

PRIMARY_FEEDS = [
    ("Banca y Negocios", "https://www.bancaynegocios.com/feed/"),
]
FALLBACK_FEEDS = [
    (
        "Banca y Negocios (vía Google News)",
        google_news_rss(
            "site:bancaynegocios.com SENIAT OR impuesto OR BCV OR banca OR inflación OR crédito when:2d"
        ),
    ),
]
TAX_FEEDS = [
    (
        "Fiscal/SENIAT Venezuela (vía Google News)",
        google_news_rss(
            'Venezuela (SENIAT OR IVA OR IGTF OR "reforma tributaria" OR "impuesto a las grandes transacciones") when:3d'
        ),
    ),
]


def fetch(max_items: int = 25) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    session = build_session()
    try:
        items = collect_from_feeds(
            source=SOURCE,
            feeds=PRIMARY_FEEDS,
            default_region="venezuela",
            warnings=result.warnings,
            session=session,
            max_items=max_items,
        )
        if not items:
            items = collect_from_feeds(
                source=SOURCE,
                feeds=FALLBACK_FEEDS,
                default_region="venezuela",
                warnings=result.warnings,
                session=session,
                max_items=max_items,
                strip_suffix=True,
            )
        tax_items = collect_from_feeds(
            source=SOURCE,
            feeds=TAX_FEEDS,
            default_region="venezuela",
            warnings=result.warnings,
            session=session,
            max_items=10,
            strip_suffix=True,
        )
        known = {i.hash_id for i in items}
        items.extend(i for i in tax_items if i.hash_id not in known)
        result.items = items[:max_items]
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(f"{SOURCE}: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("Banca y Negocios scraper falló")
    return result
