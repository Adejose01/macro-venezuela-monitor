"""Reuters: mercados globales, energía y bancos centrales.

Reuters retiró sus RSS públicos; se usan búsquedas RSS de Google News
restringidas a reuters.com (feeds públicos, sin scraping del sitio).
"""
from __future__ import annotations

import logging

from src.models import ScrapeResult
from src.scrapers import build_session, collect_from_feeds, google_news_rss

log = logging.getLogger(__name__)

SOURCE = "Reuters"

FEEDS = [
    (
        "Reuters · Bancos centrales",
        google_news_rss(
            "site:reuters.com Fed OR ECB OR \"central bank\" OR \"rate decision\" when:1d",
            lang="en-US",
            country="US",
        ),
    ),
    (
        "Reuters · Macro EE.UU.",
        google_news_rss(
            "site:reuters.com inflation OR CPI OR payrolls OR jobs OR Treasury yields when:1d",
            lang="en-US",
            country="US",
        ),
    ),
    (
        "Reuters · Energía/Commodities",
        google_news_rss(
            "site:reuters.com oil OR OPEC OR Brent OR gold OR commodities when:1d",
            lang="en-US",
            country="US",
        ),
    ),
    (
        "Reuters · Venezuela",
        google_news_rss(
            "site:reuters.com Venezuela oil OR economy OR PDVSA OR sanctions when:3d",
            lang="en-US",
            country="US",
        ),
    ),
]


def fetch(max_items: int = 25) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    try:
        result.items = collect_from_feeds(
            source=SOURCE,
            feeds=FEEDS,
            default_region="world",
            warnings=result.warnings,
            session=build_session(),
            max_items=max_items,
            strip_suffix=True,
        )
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(f"{SOURCE}: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("Reuters scraper falló")
    return result
