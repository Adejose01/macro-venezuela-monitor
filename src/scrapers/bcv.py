"""Banco Central de Venezuela: tasas oficiales y comunicados.

Fuente primaria: https://www.bcv.org.ve/ (HTML). El sitio del BCV suele tener
problemas de certificado TLS, por lo que se reintenta sin verificación y se
emite warning. Si el sitio cae, se usa Google News RSS como fallback.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

import requests
import urllib3
from bs4 import BeautifulSoup

from src.models import ScrapeResult
from src.scrapers import build_session, collect_from_feeds, google_news_rss, http_get, make_item

log = logging.getLogger(__name__)

SOURCE = "BCV"
BCV_URL = "https://www.bcv.org.ve/"
# id del <div> en la portada del BCV -> código ISO
CURRENCY_IDS = {"dolar": "USD", "euro": "EUR", "yuan": "CNY", "lira": "TRY", "rublo": "RUB"}
NEWS_HINTS = ("notas-de-prensa", "comunicado", "noticias", "nota-de-prensa", "informe")

FALLBACK_FEEDS = [
    (
        "BCV (vía Google News)",
        google_news_rss(
            '"Banco Central de Venezuela" OR BCV tasa OR encaje OR "intervención cambiaria" OR liquidez when:2d'
        ),
    ),
]


def parse_ve_number(text: str) -> float | None:
    """'36,12345678' o '1.234,56' -> float."""
    text = re.sub(r"[^\d,\.]", "", text or "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _download_home(session: requests.Session, warnings: list[str]) -> str | None:
    try:
        return http_get(BCV_URL, session=session).text
    except requests.exceptions.SSLError:
        warnings.append("BCV: certificado TLS inválido; se reintentó sin verificación SSL.")
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            return http_get(BCV_URL, session=session, verify=False).text
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"BCV: portada no disponible ({type(exc).__name__}).")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"BCV: portada no disponible ({type(exc).__name__}: {str(exc)[:100]}).")
    return None


def parse_rates(soup: BeautifulSoup) -> dict[str, object]:
    rates: dict[str, object] = {}
    for div_id, code in CURRENCY_IDS.items():
        node = soup.find(id=div_id)
        if not node:
            continue
        strong = node.find("strong")
        value = parse_ve_number(strong.get_text() if strong else node.get_text())
        if value:
            rates[code] = round(value, 4)
    fecha = soup.select_one(".date-display-single")
    if fecha:
        rates["fecha_valor"] = fecha.get_text(strip=True)
    if rates:
        rates["fuente"] = "BCV"
    return rates


def parse_news(soup: BeautifulSoup, max_items: int) -> list:
    items, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        title = a.get_text(" ", strip=True)
        if len(title) < 25 or not any(h in href.lower() for h in NEWS_HINTS):
            continue
        url = urljoin(BCV_URL, href)
        if url in seen:
            continue
        seen.add(url)
        item = make_item(
            source=SOURCE,
            title=title,
            url=url,
            published_at=None,
            default_region="venezuela",
            forced_category="bcv",
        )
        if item:
            items.append(item)
        if len(items) >= max_items:
            break
    return items


def fetch(max_items: int = 12) -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    session = build_session()
    try:
        html = _download_home(session, result.warnings)
        if html:
            soup = BeautifulSoup(html, "html.parser")
            result.fx_rates = parse_rates(soup)
            if "USD" not in result.fx_rates:
                result.warnings.append("BCV: no se pudo extraer la tasa oficial USD del HTML.")
            result.items.extend(parse_news(soup, max_items))

        # Complemento/fallback: cobertura de prensa sobre BCV (encaje, intervención, liquidez).
        extra = collect_from_feeds(
            source=SOURCE,
            feeds=FALLBACK_FEEDS,
            default_region="venezuela",
            warnings=result.warnings,
            session=session,
            max_items=max_items,
            strip_suffix=True,
        )
        known = {i.hash_id for i in result.items}
        result.items.extend(i for i in extra if i.hash_id not in known)
    except Exception as exc:  # noqa: BLE001 - nunca tumbar el pipeline
        result.warnings.append(f"BCV: error inesperado ({type(exc).__name__}: {exc}).")
        log.exception("BCV scraper falló")
    result.items = result.items[:max_items]
    return result
