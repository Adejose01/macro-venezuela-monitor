"""Bloomberg / Bloomberg Línea: macro, LatAm y mercados (feeds públicos)."""
from __future__ import annotations

import logging

from src.models import ScrapeResult
from src.scrapers import build_session, collect_from_feeds, google_news_rss

log = logging.getLogger(__name__)

SOURCE = "Bloomberg"

FEEDS = [
    ("Bloomberg Markets", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg Economics", "https://feeds.bloomberg.com/economics/news.rss"),
    (
        "Bloomberg Línea",
        "https://www.bloomberglinea.com/arc/outboundfeeds/rss/?outputType=xml",
    ),
]
FALLBACK_FEEDS = [
    (
        "Bloomberg Línea (vía Google News)",
        google_news_rss("site:bloomberglinea.com Venezuela OR economía OR mercados when:2d"),
    ),
    (
        "Bloomberg (vía Google News)",
        google_news_rss(
            "site:bloomberg.com Fed OR ECB OR inflation OR oil OR markets when:1d",
            lang="en-US",
            country="US",
        ),
    ),
]


def fetch(max_items: int = 25) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    session = build_session()
    try:
        items = collect_from_feeds(
            source=SOURCE,
            feeds=FEEDS,
            default_region="world",
            warnings=result.warnings,
            session=session,
            max_items=max_items,
        )
        if len(items) < 3:
            known = {i.hash_id for i in items}
            items += [
                i
                for i in collect_from_feeds(
                    source=SOURCE,
                    feeds=FALLBACK_FEEDS,
                    default_region="world",
                    warnings=result.warnings,
                    session=session,
                    max_items=max_items,
                    strip_suffix=True,
                )
                if i.hash_id not in known
            ]
        result.items = items[:max_items]
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(f"{SOURCE}: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("Bloomberg scraper falló")
    return result
