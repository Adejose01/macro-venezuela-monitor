"""Cripto de alto impacto: BTC, ETH, stablecoins, ETFs y regulación.

Fuentes: CoinDesk, Cointelegraph y The Block (RSS públicos). El filtro de
`make_item` descarta altcoins menores, memecoins, airdrops y análisis de
precio; aquí además se exige relevancia >= 3.
"""
from __future__ import annotations

import logging

from src.models import ScrapeResult
from src.scrapers import build_session, collect_from_feeds, google_news_rss

log = logging.getLogger(__name__)

SOURCE = "Cripto"
MIN_SCORE = 3

FEEDS = [
    # CoinDesk RSS desactivado temporalmente por HTTP 429 Too Many Requests.
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("The Block", "https://www.theblock.co/rss.xml"),
]
FALLBACK_FEEDS = [
    (
        "Cripto (vía Google News)",
        google_news_rss(
            "bitcoin ETF flows OR stablecoin regulation OR SEC crypto OR ethereum ETF when:1d",
            lang="en-US",
            country="US",
        ),
    ),
]


def fetch(max_items: int = 10) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    session = build_session()
    try:
        items = collect_from_feeds(
            source=SOURCE,
            feeds=FEEDS,
            default_region="crypto",
            warnings=result.warnings,
            session=session,
            max_items=max_items,
            item_filter=lambda i: i.relevance_score >= MIN_SCORE,
        )
        if not items:
            items = collect_from_feeds(
                source=SOURCE,
                feeds=FALLBACK_FEEDS,
                default_region="crypto",
                warnings=result.warnings,
                session=session,
                max_items=max_items,
                strip_suffix=True,
                item_filter=lambda i: i.relevance_score >= MIN_SCORE,
            )
        result.items = items
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(f"{SOURCE}: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("Crypto scraper falló")
    return result
