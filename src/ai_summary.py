"""Resumen jerarquizado VENEZUELA → MUNDO → CRIPTO.

- Modo LLM: endpoint OpenAI-compatible (`/chat/completions`). Funciona con
  OpenAI y con Gemini (LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai).
- Modo extractivo: 100% local, sin red, respetando el mismo orden editorial.
Cualquier fallo del LLM cae limpiamente al modo extractivo con un warning.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import requests

from src.models import (
    REGION_ORDER,
    VENEZUELA_KEYS,
    NewsItem,
    SummaryBlock,
    normalize_text,
)

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_MODEL = "gemini-2.5-flash"
LLM_TIMEOUT = 90
MAX_ITEMS_FOR_LLM = 70

SYSTEM_PROMPT = """Eres el editor jefe de un boletín macroeconómico profesional sobre Venezuela.
Redactas en español neutro, tono sobrio, ejecutivo y sin sensacionalismo.

REGLA DE IDIOMA (OBLIGATORIA):
- El 100% de tu respuesta DEBE estar traducido y redactado en español (incluidos todos los
  bullets de Venezuela, Mundo, Cripto y titulares_prioritarios), aunque las noticias originales
  estén en inglés u otro idioma.
- Conserva intactos los tickers y siglas reconocidas: BTC, ETH, USDT, USDC, ETF, SEC, CFTC,
  DeFi, BCV, BVC, SENIAT, IVA, IGTF, ISLR, PIB, Fed, BCE, FOMC, OPEP.

JERARQUÍA OBLIGATORIA (no la alteres nunca):
1. VENEZUELA (cobertura intensiva y con profundidad analítica):
   - fiscal_seniat: reformas fiscales y tributarias, SENIAT, IVA/ISLR/IGTF, Gaceta Oficial, presupuesto, aranceles.
   - monetario_bcv: BCV (tasa oficial, encaje legal, intervención cambiaria, liquidez monetaria), política monetaria.
   - bvc: Bolsa de Valores de Caracas (acciones, volumen, IBC, emisiones, hechos relevantes).
   - economia_real: inflación, crédito bancario, comercio, petróleo/PDVSA, sector privado.
   - riesgos: 2-4 riesgos concretos a vigilar (cambiario, inflacionario, fiscal, sanciones, liquidez).
2. MUNDO (resumen tranquilo y ejecutivo, EXACTAMENTE 3-4 bullets): Fed/BCE, inflación y empleo de EE.UU.,
   commodities/energía y movimientos macro globales relevantes, idealmente con su lectura para Venezuela.
3. CRIPTO (SOLO 2-4 puntos de alto impacto sistémico): BTC, ETH, stablecoins (USDT/USDC), flujos de ETF,
   regulación clave y eventos macro que muevan liquidez. Nunca altcoins menores, memecoins, airdrops ni
   predicciones de precio. Si no hay nada sistémico, devuelve una lista vacía.

FILTRO ANTI-RUIDO ESTRICTO:
- DESCARTA política vacía, declaraciones partidistas, chismes y cobertura electoral sin efecto económico,
  fiscal o monetario directo.
- Prioriza siempre reformas fiscales, cambios tributarios/regulatorios, medidas monetarias y datos duros.
- No inventes cifras ni hechos: usa solo la información suministrada. Si un sub-bloque no tiene
  información, devuelve lista vacía.
- Cada bullet: 1-2 frases, concreto, con la cifra clave si existe.

Responde ÚNICAMENTE con un objeto JSON válido con esta forma exacta:
{
  "venezuela_intensivo": {
    "fiscal_seniat": ["..."], "monetario_bcv": ["..."], "bvc": ["..."],
    "economia_real": ["..."], "riesgos": ["..."]
  },
  "mundo_resumen": ["...", "...", "..."],
  "cripto_clave": ["...", "..."],
  "titulares_prioritarios": ["máximo 5 titulares, primero los de Venezuela"]
}"""

CATEGORY_TO_VKEY = {
    "fiscal_tax": "fiscal_seniat",
    "monetary": "monetario_bcv",
    "bcv": "monetario_bcv",
    "bvc": "bvc",
    "macro": "economia_real",
}
RISK_TERMS = re.compile(
    r"\b(inflacion|devaluaci|deprecia|brecha|sancion|deuda|escasez|recesion|caida|"
    r"contraccion|riesgo|impago|default|alza|crisis|volatilidad)"
)


# --------------------------------------------------------------------------- #
# Modo extractivo
# --------------------------------------------------------------------------- #
def _bullet(item: NewsItem) -> str:
    source = item.source.replace(" (vía Google News)", "")
    return f"{item.title} ({source})"


def _ranked(items: list[NewsItem]) -> list[NewsItem]:
    return sorted(items, key=lambda i: i.relevance_score, reverse=True)


def extractive_summary(
    items: list[NewsItem],
    fx_rates: dict[str, Any] | None = None,
    market_data: dict[str, Any] | None = None,
) -> SummaryBlock:
    fx_rates = fx_rates or {}
    market_data = market_data or {}
    block = SummaryBlock(mode="extractivo")
    ve = _ranked([i for i in items if i.region == "venezuela"])
    world = _ranked([i for i in items if i.region == "world"])
    crypto = _ranked([i for i in items if i.region == "crypto"])

    if isinstance(fx_rates.get("USD"), (int, float)):
        fecha = fx_rates.get("fecha_valor", "")
        line = f"Tasa oficial BCV: {fx_rates['USD']:,.4f} Bs/USD"
        if isinstance(fx_rates.get("EUR"), (int, float)):
            line += f" · {fx_rates['EUR']:,.4f} Bs/EUR"
        if fecha:
            line += f" (fecha valor {fecha})"
        if isinstance(fx_rates.get("USD_var_pct"), (int, float)):
            line += f"; variación vs. lectura previa: {fx_rates['USD_var_pct']:+.2f}%"
        block.venezuela_intensivo["monetario_bcv"].append(line + ".")
    if isinstance(market_data.get("IBC"), (int, float)):
        line = f"IBC (BVC): {market_data['IBC']:,.2f} pts"
        if isinstance(market_data.get("IBC_var_pct"), (int, float)):
            line += f" ({market_data['IBC_var_pct']:+.2f}%)"
        block.venezuela_intensivo["bvc"].append(line + ".")

    for item in ve:
        key = CATEGORY_TO_VKEY.get(item.category, "economia_real")
        if len(block.venezuela_intensivo[key]) < 5:
            block.venezuela_intensivo[key].append(_bullet(item))
    for item in ve:
        if len(block.venezuela_intensivo["riesgos"]) >= 3:
            break
        title_norm = normalize_text(item.title).replace("capital de riesgo", "")
        if RISK_TERMS.search(title_norm):
            block.venezuela_intensivo["riesgos"].append(item.title)

    block.mundo_resumen = [_bullet(i) for i in world[:4]]
    strong_crypto = [i for i in crypto if i.relevance_score >= 4] or crypto
    block.cripto_clave = [_bullet(i) for i in strong_crypto[:4]]

    prioritized: list[str] = []
    for region in REGION_ORDER:
        quota = {"venezuela": 3, "world": 1, "crypto": 1}[region]
        prioritized += [i.title for i in _ranked([x for x in items if x.region == region])[:quota]]
    block.titulares_prioritarios = prioritized[:5]
    return block


# --------------------------------------------------------------------------- #
# Modo LLM
# --------------------------------------------------------------------------- #
def _build_user_prompt(
    items: list[NewsItem], fx_rates: dict[str, Any], market_data: dict[str, Any], slot: str
) -> str:
    ordered = sorted(
        items, key=lambda i: (REGION_ORDER.index(i.region), -i.relevance_score)
    )[:MAX_ITEMS_FOR_LLM]
    lines = [
        json.dumps(
            {
                "region": i.region,
                "categoria": i.category,
                "relevancia": i.relevance_score,
                "fuente": i.source,
                "titular": i.title,
                "extracto": i.summary[:260],
            },
            ensure_ascii=False,
        )
        for i in ordered
    ]
    return (
        f"Edición: {slot} (hora de Venezuela).\n"
        f"Tasas oficiales BCV: {json.dumps(fx_rates, ensure_ascii=False)}\n"
        f"Mercado BVC: {json.dumps(market_data, ensure_ascii=False)}\n\n"
        "Noticias (una por línea, JSON):\n" + "\n".join(lines)
    )


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("la respuesta del LLM no contiene JSON")
    return json.loads(text[start : end + 1])


def _as_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()][:limit]


def _call_llm(user_prompt: str) -> dict[str, Any]:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    base_url = (os.getenv("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model = os.getenv("LLM_MODEL") or DEFAULT_MODEL
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=LLM_TIMEOUT,
    )
    if resp.status_code == 400 and "response_format" in resp.text:
        payload.pop("response_format")  # proveedores sin soporte de JSON mode
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=LLM_TIMEOUT,
        )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return _extract_json(content)


def summarize(
    items: list[NewsItem],
    fx_rates: dict[str, Any] | None = None,
    market_data: dict[str, Any] | None = None,
    slot: str = "AM",
    use_llm: bool = True,
) -> tuple[SummaryBlock, list[str]]:
    """Devuelve (SummaryBlock, warnings). Nunca lanza."""
    fx_rates = fx_rates or {}
    market_data = market_data or {}
    warnings: list[str] = []
    fallback = extractive_summary(items, fx_rates, market_data)

    if not use_llm:
        return fallback, warnings
    if not os.getenv("LLM_API_KEY", "").strip():
        warnings.append("IA: LLM_API_KEY no configurada; se usó resumen extractivo local.")
        return fallback, warnings
    if not items:
        return fallback, warnings

    try:
        data = _call_llm(_build_user_prompt(items, fx_rates, market_data, slot))
        ve_raw = data.get("venezuela_intensivo") or {}
        block = SummaryBlock(
            venezuela_intensivo={k: _as_list(ve_raw.get(k), 6) for k in VENEZUELA_KEYS},
            mundo_resumen=_as_list(data.get("mundo_resumen"), 4),
            cripto_clave=_as_list(data.get("cripto_clave"), 4),
            titulares_prioritarios=_as_list(data.get("titulares_prioritarios"), 5),
            mode="llm",
        )
        # Completar huecos con extractivo para no dejar secciones vacías por error del modelo.
        if not any(block.venezuela_intensivo.values()):
            block.venezuela_intensivo = fallback.venezuela_intensivo
        if not block.mundo_resumen:
            block.mundo_resumen = fallback.mundo_resumen
        if not block.titulares_prioritarios:
            block.titulares_prioritarios = fallback.titulares_prioritarios
        return block, warnings
    except Exception as exc:  # noqa: BLE001 - fallback limpio
        msg = f"IA: fallo del LLM ({type(exc).__name__}: {str(exc)[:150]}); se usó resumen extractivo."
        log.warning(msg)
        warnings.append(msg)
        return fallback, warnings
