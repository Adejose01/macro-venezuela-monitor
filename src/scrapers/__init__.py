"""Utilidades compartidas por los scrapers.

- Sesión HTTP robusta: User-Agent realista, timeouts y reintentos con backoff.
- Lectura de RSS/Atom (feedparser) y feeds de Google News como fallback.
- Filtro editorial anti-ruido + clasificación región/categoría + relevancia 1-5.

Ningún helper de alto nivel lanza excepciones hacia el pipeline: los fallos se
registran como warnings y se devuelve una lista vacía.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable
from urllib.parse import quote_plus, urlparse

import feedparser
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.models import NewsItem, normalize_text

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = (8, 20)  # (connect, read) en segundos
MAX_AGE_HOURS = 48


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def build_session(retries: int = 3, backoff: float = 1.5) -> requests.Session:
    """Sesión con reintentos exponenciales (1.5s, 3s, 6s...) ante 429/5xx."""
    session = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=backoff,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_maxsize=10)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "application/rss+xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "es-VE,es;q=0.9,en-US;q=0.8,en;q=0.7",
        }
    )
    return session


def http_get(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] | float = DEFAULT_TIMEOUT,
    verify: bool = True,
) -> requests.Response:
    """GET con reintentos. Lanza excepción (los scrapers la capturan)."""
    s = session or build_session()
    resp = s.get(url, timeout=timeout, verify=verify)
    resp.raise_for_status()
    return resp


# --------------------------------------------------------------------------- #
# RSS
# --------------------------------------------------------------------------- #
def google_news_rss(query: str, lang: str = "es-419", country: str = "VE") -> str:
    """URL de búsqueda RSS pública de Google News (fallback universal)."""
    ceid_lang = lang.split("-")[0] if country == "US" else lang
    return (
        f"https://news.google.com/rss/search?q={quote_plus(query)}"
        f"&hl={lang}&gl={country}&ceid={country}:{ceid_lang}"
    )


def _entry_datetime(entry: dict) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key)
        if st:
            try:
                return datetime(*st[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
    return None


def clean_html(text: str, limit: int = 400) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit]


def fetch_rss(url: str, *, session: requests.Session | None = None) -> list[dict]:
    """Descarga y parsea un feed. Lanza excepción si no hay entradas válidas."""
    resp = http_get(url, session=session)
    parsed = feedparser.parse(resp.content)
    if not parsed.entries:
        reason = getattr(parsed, "bozo_exception", "feed vacío")
        raise ValueError(f"feed sin entradas ({reason})")
    out: list[dict] = []
    for e in parsed.entries:
        title = clean_html(e.get("title", ""), 300)
        link = e.get("link", "")
        if not title or not link:
            continue
        out.append(
            {
                "title": title,
                "url": link,
                "published_at": _entry_datetime(e),
                "summary": clean_html(e.get("summary", "") or e.get("description", "")),
            }
        )
    return out


def strip_source_suffix(title: str) -> str:
    """Google News añade ' - Medio' al final del titular."""
    return re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", title).strip()


# --------------------------------------------------------------------------- #
# Filtro editorial
# --------------------------------------------------------------------------- #
def _kw(words: Iterable[str]) -> re.Pattern[str]:
    """Compila palabras clave normalizadas. Sufijo '*' = coincidencia por prefijo."""
    parts = []
    for w in words:
        w = normalize_text(w)
        if w.endswith("*"):
            parts.append(r"\b" + re.escape(w[:-1]))
        else:
            parts.append(r"\b" + re.escape(w) + r"\b")
    return re.compile("|".join(parts))


POLITICAL_NOISE = _kw([
    "eleccion*", "electoral*", "candidat*", "campana electoral", "partido politico",
    "oposicion", "opositor*", "chavismo", "chavista*", "diputad*", "mitin", "encuesta*",
    "primarias", "cne", "dialogo politico", "farandula", "chisme*", "polemica",
    "senador*", "congresista*", "campaign", "poll", "polls", "election*", "candidate*",
    "republican*", "democrat*", "impeachment", "celebrity", "gossip", "manifestacion*",
    "protesta*", "detenido*", "preso* politico*",
])

NON_ECONOMIC_BLACKLIST = _kw([
    # Judicial / policial / sucesos
    "orden de captura", "ordenes de captura", "arrest warrant*", "imputad*",
    "homicidio*", "asesinato*", "femicidio*", "secuestro*", "narcotrafico",
    "tribunal penal", "condenad* a prision", "prision preventiva", "extradicion*",
    "robos", "hurto*", "sicariato",
    # Deportes / resultados / entretenimiento
    "beisbol", "lvbp", "mlb", "serie del caribe", "ligas mayores", "futbol",
    "vinotinto", "champions league", "liga espanola", "premier league", "nba",
    "nfl", "formula 1", "tenis", "boxeo", "baloncesto", "marcador", "playoff*",
    "campeonato*", "torneo*", "goleada", "cuadrangular", "jonron*", "inning*",
    "miss venezuela", "telenovela*", "farandula", "concierto*", "horoscopo*",
    "loteria*", "resultados deportivos",
])

ECONOMIC_SIGNALS = _kw([
    # Español
    "impuesto*", "tribut*", "seniat", "iva", "islr", "igtf", "fiscal*", "presupuesto*",
    "deuda", "bono*", "bcv", "banco central", "encaje*", "tasa*", "tipo de cambio",
    "dolar*", "bolivar*", "euro", "inflacion*", "liquidez", "credito*", "intervencion*",
    "mesa de cambio", "bolsa", "bvc", "accion*", "ibc", "emision*", "pib", "export*",
    "import*", "petrol*", "pdvsa", "opep", "arancel*", "economi*", "financ*", "banca",
    "banco*", "mercado*", "inversion*", "precio*", "salario*", "empleo", "desempleo",
    "comercio", "industria*", "produccion", "consumo", "recaudacion", "gaceta oficial",
    "licencia*", "sancion*", "divisa*", "cambiari*", "reservas", "oro", "gas", "crudo",
    "materias primas", "energia", "empresa*", "sector privado", "fed", "bce", "reserva federal",
    # Inglés
    "rate*", "inflation", "cpi", "pce", "payroll*", "jobs", "jobless", "unemployment",
    "yield*", "treasur*", "bond*", "stock*", "equit*", "market*", "oil", "brent", "wti",
    "opec", "commodit*", "gold", "copper", "gdp", "recession", "tariff*", "stimulus",
    "central bank", "ecb", "fomc", "powell", "lagarde", "dollar", "currency", "economy",
    "economic*", "fiscal", "tax*", "budget", "debt", "earnings", "investor*", "growth",
    "trade", "lng", "energy", "fund*", "bank*",
])

CATEGORY_PATTERNS: dict[str, re.Pattern[str]] = {
    "bvc": _kw([
        "bvc", "bolsa de valores de caracas", "bolsa de caracas", "ibc", "hecho relevante",
        "hechos relevantes", "papeles comerciales", "obligaciones quirografarias",
        "casa de bolsa", "sunaval", "mercado de valores",
    ]),
    "bcv": _kw([
        "bcv", "banco central de venezuela", "tasa oficial", "dolar oficial",
        "tipo de cambio oficial", "mesa de cambio", "mesas de cambio", "intervencion cambiaria",
    ]),
    "fiscal_tax": _kw([
        "seniat", "impuesto*", "tribut*", "iva", "islr", "igtf", "reforma fiscal",
        "presupuesto*", "gaceta oficial", "contribuyente*", "arancel*", "recaudacion",
        "tax*", "tariff*", "budget", "fiscal",
    ]),
    "monetary": _kw([
        "encaje*", "liquidez", "politica monetaria", "tasa de interes", "tasas de interes",
        "inflacion*", "credito*", "fed", "bce", "reserva federal", "fomc", "ecb",
        "central bank", "banco central", "rate cut*", "rate hike*", "interest rate*",
        "inflation", "cpi", "pce", "monetary",
    ]),
    "crypto_core": _kw([
        "bitcoin", "btc", "ethereum", "ether", "eth", "stablecoin*", "usdt", "usdc",
        "tether", "circle", "spot etf", "etf*", "crypto regulation", "mica", "sec",
        "criptomoneda*", "cripto*",
    ]),
}

PRIORITY_BOOST = _kw([
    "reforma*", "seniat", "encaje*", "intervencion cambiaria", "politica monetaria",
    "gaceta oficial", "hecho relevante", "decreto*", "igtf", "inflacion",
    "tasa de interes", "rate decision", "fomc", "cpi", "payrolls", "opec", "opep",
    "sanciones", "licencia*", "liquidez", "emision", "etf flow*", "approval",
])

VENEZUELA_MARKERS = _kw([
    "venezuela", "venezolan*", "caracas", "bcv", "pdvsa", "seniat", "bolivar*", "bvc",
    "sudeban", "maracaibo", "chevron venezuela",
])

FOREIGN_MARKERS = _kw([
    "colombia*", "mexic*", "argentin*", "chile*", "brasil*", "brazil", "peru*", "ecuador*",
    "estados unidos", "ee.uu", "eeuu", "eurozona", "europa", "china", "japon", "rusia",
    "bce", "fed", "reserva federal", "wall street", "panama", "bolivia", "uruguay",
    "paraguay", "espana", "india", "alemania", "reino unido",
])

CRYPTO_CORE = _kw([
    "bitcoin", "btc", "ethereum", "ether", "eth", "stablecoin*", "usdt", "usdc", "tether",
    "circle", "etf*", "sec", "cftc", "regulat*", "regulacion", "mica", "fed", "liquidity",
    "treasury", "blackrock", "fidelity", "strategy", "microstrategy", "genius act",
    "clarity act", "custody", "basel",
])
CRYPTO_SYSTEMIC = _kw([
    "etf*", "sec", "cftc", "regulat*", "regulacion", "stablecoin*", "tether", "usdt", "usdc",
    "fed", "treasury", "blackrock", "genius act", "clarity act", "mica", "liquidity",
    "inflow*", "outflow*", "reserve*", "law", "bill", "ban", "approval", "approve*",
])
CRYPTO_NOISE = _kw([
    "memecoin*", "meme coin*", "dogecoin", "doge", "shib*", "pepe", "bonk", "airdrop*",
    "nft*", "presale", "price prediction*", "price analysis", "altcoin*", "giveaway",
    "pump", "token unlock*", "gamefi", "play-to-earn", "sponsored", "patrocinado",
])


def is_political_noise(text_norm: str) -> bool:
    """Política sin impacto económico directo -> ruido."""
    return bool(POLITICAL_NOISE.search(text_norm)) and not ECONOMIC_SIGNALS.search(text_norm)


def classify_category(text_norm: str, region: str) -> str:
    if region == "crypto":
        return "crypto_core"
    order = ("bvc", "bcv", "fiscal_tax", "monetary") if region == "venezuela" else (
        "monetary", "fiscal_tax"
    )
    for cat in order:
        if CATEGORY_PATTERNS[cat].search(text_norm):
            return cat
    return "macro"


def score_relevance(text_norm: str, region: str, category: str) -> int:
    score = 1
    if ECONOMIC_SIGNALS.search(text_norm):
        score += 1
    if category in ("fiscal_tax", "monetary", "bcv", "bvc"):
        score += 1
    if PRIORITY_BOOST.search(text_norm):
        score += 1
    if region == "venezuela":
        score += 1
    if region == "crypto" and CRYPTO_CORE.search(text_norm):
        score += 1
    if region == "crypto" and CRYPTO_SYSTEMIC.search(text_norm):
        score += 1
    return max(1, min(5, score))


def is_valid_url(url: str) -> bool:
    try:
        parsed = urlparse((url or "").strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except ValueError:
        return False


def make_item(
    *,
    source: str,
    title: str,
    url: str,
    published_at: datetime | None,
    default_region: str,
    summary: str = "",
    forced_category: str | None = None,
    require_economic_signal: bool | None = None,
) -> NewsItem | None:
    """Construye un NewsItem aplicando filtro anti-ruido y clasificación.

    Devuelve None si la noticia es ruido (política vacía, sucesos, deportes,
    fragmentos cortos < 4 palabras, sin URL válida o altcoins menores).
    """
    title = re.sub(r"\s+", " ", (title or "")).strip()
    url = (url or "").strip()
    if not title or len(title.split()) < 4 or not is_valid_url(url):
        return None
    text = normalize_text(f"{title} {summary}")
    title_norm = normalize_text(title)

    if NON_ECONOMIC_BLACKLIST.search(title_norm):
        return None

    if is_political_noise(text):
        return None

    region = default_region
    if default_region == "world" and VENEZUELA_MARKERS.search(title_norm):
        region = "venezuela"
    elif (
        default_region == "venezuela"
        and FOREIGN_MARKERS.search(title_norm)
        and not VENEZUELA_MARKERS.search(title_norm)
    ):
        # Medio venezolano cubriendo otro país / bancos centrales globales -> MUNDO
        region = "world"

    if region == "crypto":
        if CRYPTO_NOISE.search(title_norm) or not CRYPTO_CORE.search(title_norm):
            return None

    if require_economic_signal is None:
        require_economic_signal = region == "world"
    if require_economic_signal and not ECONOMIC_SIGNALS.search(text):
        return None

    category = forced_category or classify_category(text, region)
    score = score_relevance(text, region, category)
    try:
        return NewsItem(
            source=source,
            title=title,
            url=url,
            published_at=published_at,
            region=region,  # type: ignore[arg-type]
            category=category,  # type: ignore[arg-type]
            relevance_score=score,
            summary=summary,
        )
    except ValueError as exc:  # contrato violado -> descartar sin tumbar
        log.debug("Item descartado (%s): %s", exc, title)
        return None


def is_recent(dt: datetime | None, hours: int = MAX_AGE_HOURS) -> bool:
    if dt is None:
        return True  # sin fecha: se conserva (la dedupe evita repeticiones)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - dt <= timedelta(hours=hours)


def collect_from_feeds(
    *,
    source: str,
    feeds: Iterable[tuple[str, str]],
    default_region: str,
    warnings: list[str],
    session: requests.Session | None = None,
    max_items: int = 25,
    strip_suffix: bool = False,
    item_filter: Callable[[NewsItem], bool] | None = None,
    forced_category: str | None = None,
) -> list[NewsItem]:
    """Recorre varios feeds (etiqueta, url); un feed caído solo genera warning."""
    session = session or build_session()
    items: dict[str, NewsItem] = {}
    for label, url in feeds:
        try:
            entries = fetch_rss(url, session=session)
        except Exception as exc:  # noqa: BLE001 - fallback seguro
            msg = f"{source}: feed '{label}' no disponible ({type(exc).__name__}: {str(exc)[:120]})"
            log.warning(msg)
            warnings.append(msg)
            continue
        for e in entries:
            if not is_recent(e["published_at"]):
                continue
            title = strip_source_suffix(e["title"]) if strip_suffix else e["title"]
            item = make_item(
                source=label,
                title=title,
                url=e["url"],
                published_at=e["published_at"],
                default_region=default_region,
                summary=e["summary"],
                forced_category=forced_category,
            )
            if item is None or (item_filter and not item_filter(item)):
                continue
            prev = items.get(item.hash_id)
            if prev is None or item.relevance_score > prev.relevance_score:
                items[item.hash_id] = item
    ranked = sorted(
        items.values(),
        key=lambda i: (i.relevance_score, i.published_at or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    return ranked[:max_items]
