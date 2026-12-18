"""Traductor automático de titulares al español con caché local y fallback seguro.

- Solo traduce titulares detectados como no-español (p. ej. inglés) antes de
  generar el resumen extractivo, el PDF y el mensaje de Telegram.
- Usa timeout, reintentos con backoff y caché persistente en `.state/translations.json`.
- Si falla la red o el servicio, conserva el titular original y devuelve un warning
  para el anexo del PDF (nunca tumba el pipeline).
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.models import NewsItem, normalize_text

log = logging.getLogger(__name__)

TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
TIMEOUT = (5, 12)
MAX_CACHE_ENTRIES = 1500

_SPANISH_CHARS = re.compile(r"[áéíóúüñÁÉÍÓÚÜÑ¿¡]")
_SPANISH_WORDS = re.compile(
    r"\b(el|la|los|las|del|al|para|por|con|sin|sobre|tras|ante|segun|entre|hasta|"
    r"desde|hacia|una|unos|unas|que|como|pero|mas|este|esta|estos|estas|fue|son|sera|"
    r"venezuela|venezolano|venezolana|dolar|dolares|bolivar|bolivares|impuesto|impuestos|"
    r"tasa|tasas|inflacion|credito|creditos|banco|bancos|banca|mercado|mercados|"
    r"economia|economico|fiscal|tributario|anuncia|sube|baja|cae|aumenta|reduce|"
    r"aprueba|preve|reporta|advierte|busca|registra|publica|crece|cierra|abre)\b"
)
_ENGLISH_WORDS = re.compile(
    r"\b(the|and|for|with|from|that|this|these|those|after|amid|over|under|into|"
    r"says|say|said|will|would|could|should|new|more|most|high|higher|low|lower|"
    r"rate|rates|inflation|market|markets|stock|stocks|oil|gold|treasury|yield|yields|"
    r"central|bank|banks|banking|crypto|stablecoin|stablecoins|bitcoin|ethereum|"
    r"report|reports|warns|warn|cuts|cut|hike|hikes|rises|rise|falls|fall|drops|drop|"
    r"gains|moves|weighs|near|approval|approve|approved|flows|inflows|outflows|"
    r"jobs|jobless|payrolls|growth|economy|economic|trade|tariff|tariffs|tax|taxes|"
    r"ahead|as|to|of|in|on|at|by|is|are|was|were|has|have)\b"
)


def needs_translation(text: str) -> bool:
    """Heurística ligera para detectar titulares que no están en español."""
    text = (text or "").strip()
    if not text:
        return False
    if _SPANISH_CHARS.search(text):
        return False
    norm = normalize_text(text)
    es_hits = len(_SPANISH_WORDS.findall(norm))
    en_hits = len(_ENGLISH_WORDS.findall(norm))
    if es_hits >= 2 and en_hits <= es_hits:
        return False
    return en_hits >= 2 or (en_hits == 1 and es_hits == 0)


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        status=2,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
    )
    return session


def _translate_text(text: str, session: requests.Session) -> str:
    resp = session.get(
        TRANSLATE_URL,
        params={"client": "gtx", "sl": "auto", "tl": "es", "dt": "t", "q": text},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError("respuesta inesperada del traductor")
    translated = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0])
    translated = re.sub(r"\s+", " ", translated).strip()
    if not translated:
        raise ValueError("traducción vacía")
    return translated


def _load_cache(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_cache(path: Path, cache: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(cache) > MAX_CACHE_ENTRIES:
        keys = list(cache.keys())[-MAX_CACHE_ENTRIES:]
        cache = {k: cache[k] for k in keys}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def translate_items(
    items: list[NewsItem],
    cache_path: Path,
    persist: bool = True,
) -> tuple[list[NewsItem], list[str]]:
    """Traduce al español los títulos de `items` que lo requieran (in-place).

    Conserva `item.hash_id` intacto para no romper la deduplicación.
    """
    warnings: list[str] = []
    if not items:
        return items, warnings

    cache = _load_cache(cache_path)
    cache_dirty = False
    session: requests.Session | None = None
    failed = 0
    last_err = ""
    translated_count = 0

    for item in items:
        original = item.title
        if not needs_translation(original):
            continue
        cached = cache.get(original)
        if cached:
            item.title = cached
            translated_count += 1
            continue
        if session is None:
            session = _build_session()
        try:
            es_title = _translate_text(original, session)
            item.title = es_title
            cache[original] = es_title
            cache_dirty = True
            translated_count += 1
        except Exception as exc:  # noqa: BLE001 - fallback seguro
            failed += 1
            last_err = f"{type(exc).__name__}: {str(exc)[:80]}"
            log.debug("No se pudo traducir %r (%s)", original, last_err)

    if cache_dirty and persist:
        try:
            _save_cache(cache_path, cache)
        except OSError as exc:
            warnings.append(f"Traducción: no se pudo guardar caché ({exc}).")

    if failed:
        warnings.append(
            f"Traducción: no se pudieron traducir {failed} titular(es) al español "
            f"({last_err}); se conservó el texto original."
        )
    elif translated_count:
        log.info("Traducidos al español %d titular(es) (caché/API).", translated_count)

    return items, warnings
