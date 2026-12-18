"""Monitor de tasa USDT/VES en Binance P2P (con filtro de liquidez y fallback seguro).

Consulta el endpoint público de anuncios P2P de Binance (BUY USDT con VES),
filtra anuncios con liquidez y reputación mínima y calcula la mediana de los
mejores precios válidos. Si el endpoint bloquea (p. ej. desde IPs de GitHub
Actions) o falla, registra un warning sin tumbar el pipeline.
"""
from __future__ import annotations

import logging
import statistics
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.models import ScrapeResult
from src.scrapers import USER_AGENT

log = logging.getLogger(__name__)

SOURCE = "Binance P2P"
BINANCE_P2P_URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"
TIMEOUT = (6, 15)

# Filtros de liquidez / calidad del anuncio
MIN_AVAILABLE_USDT = 100.0
MIN_FINISH_RATE = 0.85
MIN_MONTH_ORDERS = 10
SAMPLE_SIZE = 10


def _build_p2p_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        status=2,
        backoff_factor=1.2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"POST"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://p2p.binance.com",
            "Referer": "https://p2p.binance.com/es/trade/all-payments/USDT?fiat=VES",
        }
    )
    return session


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_p2p_ads(data: dict[str, Any]) -> dict[str, Any]:
    """Filtra anuncios por liquidez/reputación y devuelve tasa mediana."""
    raw_ads = data.get("data") or []
    prices: list[float] = []
    for entry in raw_ads:
        if not isinstance(entry, dict):
            continue
        adv = entry.get("adv") or {}
        advertiser = entry.get("advertiser") or {}
        price = _to_float(adv.get("price"))
        avail = _to_float(adv.get("tradableQuantity"))
        finish_rate = _to_float(advertiser.get("monthFinishRate"), 1.0)
        orders = int(_to_float(advertiser.get("monthOrderCount"), MIN_MONTH_ORDERS))
        if price <= 0 or avail < MIN_AVAILABLE_USDT:
            continue
        if finish_rate < MIN_FINISH_RATE or orders < MIN_MONTH_ORDERS:
            continue
        prices.append(price)
        if len(prices) >= SAMPLE_SIZE:
            break

    if not prices:
        return {}
    return {
        "USDT_VES": round(statistics.median(prices), 4),
        "USDT_VES_min": round(min(prices), 4),
        "USDT_VES_max": round(max(prices), 4),
        "USDT_VES_ads": len(prices),
    }


def fetch() -> ScrapeResult:
    result = ScrapeResult(source=SOURCE)
    payload = {
        "fiat": "VES",
        "page": 1,
        "rows": 20,
        "tradeType": "BUY",
        "asset": "USDT",
        "countries": [],
        "proMerchantAds": False,
        "shieldMerchantAds": False,
        "filterType": "all",
        "periods": [],
        "additionalKycVerifyFilter": 0,
        "publisherType": None,
        "payTypes": [],
    }
    try:
        session = _build_p2p_session()
        resp = session.post(BINANCE_P2P_URL, json=payload, timeout=TIMEOUT)
        resp.raise_for_status()
        parsed = parse_p2p_ads(resp.json())
        if not parsed:
            result.warnings.append(
                f"{SOURCE}: sin anuncios USDT/VES que cumplan el filtro de liquidez."
            )
        else:
            result.fx_rates = parsed
    except Exception as exc:  # noqa: BLE001 - fallback seguro sin tumbar el pipeline
        msg = f"{SOURCE}: no disponible ({type(exc).__name__}: {str(exc)[:120]})."
        log.warning(msg)
        result.warnings.append(msg)
    return result
