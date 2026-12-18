"""Contrato de datos común del pipeline macro-venezuela-monitor.

Todos los módulos (scrapers, IA, gráficos, PDF y Telegram) intercambian
exclusivamente estas estructuras. La jerarquía editorial es fija:
VENEZUELA → MUNDO → CRIPTO.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

Region = Literal["venezuela", "world", "crypto"]
Category = Literal["fiscal_tax", "monetary", "bcv", "bvc", "macro", "crypto_core"]
RunSlot = Literal["AM", "PM"]

# Orden editorial obligatorio (reporte, Telegram, gráficos y PDF).
REGION_ORDER: tuple[str, ...] = ("venezuela", "world", "crypto")
VALID_REGIONS = frozenset(REGION_ORDER)
VALID_CATEGORIES = frozenset({"fiscal_tax", "monetary", "bcv", "bvc", "macro", "crypto_core"})

REGION_LABELS: dict[str, str] = {
    "venezuela": "1. VENEZUELA (Intensivo)",
    "world": "2. MUNDO",
    "crypto": "3. CRIPTO",
}
CATEGORY_LABELS: dict[str, str] = {
    "fiscal_tax": "Fiscal / Tributario / SENIAT",
    "monetary": "Política monetaria",
    "bcv": "BCV",
    "bvc": "BVC",
    "macro": "Macro / Economía real",
    "crypto_core": "Cripto sistémico",
}

# Sub-bloques de la sección Venezuela en el resumen.
VENEZUELA_KEYS: tuple[str, ...] = (
    "fiscal_seniat",
    "monetario_bcv",
    "bvc",
    "economia_real",
    "riesgos",
)
VENEZUELA_KEY_LABELS: dict[str, str] = {
    "fiscal_seniat": "Reformas fiscales / Tributario / SENIAT",
    "monetario_bcv": "Política monetaria y BCV (tasas, encaje, intervención, liquidez)",
    "bvc": "Bolsa de Valores de Caracas (BVC)",
    "economia_real": "Economía real (inflación, crédito, comercio, sector privado)",
    "riesgos": "Riesgos a vigilar",
}


def normalize_text(text: str) -> str:
    """Minúsculas, sin acentos y con espacios colapsados (para matching)."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip().lower()


def make_hash_id(title: str, url: str = "") -> str:
    """Hash estable basado en el titular normalizado.

    Usar el titular (y no la URL) permite deduplicar la misma noticia
    replicada por varias fuentes o por agregadores (Google News).
    """
    key = re.sub(r"[^a-z0-9]+", "", normalize_text(title))
    if not key:
        key = url.strip().lower()
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


@dataclass
class NewsItem:
    source: str
    title: str
    url: str
    published_at: datetime | None
    region: Region
    category: Category
    relevance_score: int = 1
    hash_id: str = ""
    summary: str = ""

    def __post_init__(self) -> None:
        if self.region not in VALID_REGIONS:
            raise ValueError(f"region inválida: {self.region!r}")
        if self.category not in VALID_CATEGORIES:
            raise ValueError(f"category inválida: {self.category!r}")
        self.relevance_score = max(1, min(5, int(self.relevance_score)))
        self.title = re.sub(r"\s+", " ", self.title or "").strip()
        if not self.hash_id:
            self.hash_id = make_hash_id(self.title, self.url)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["published_at"] = self.published_at.isoformat() if self.published_at else None
        return data


@dataclass
class SummaryBlock:
    # Claves: ver VENEZUELA_KEYS.
    venezuela_intensivo: dict[str, list[str]] = field(
        default_factory=lambda: {k: [] for k in VENEZUELA_KEYS}
    )
    mundo_resumen: list[str] = field(default_factory=list)  # 3-4 bullets ejecutivos
    cripto_clave: list[str] = field(default_factory=list)  # 2-4 puntos de alto impacto
    titulares_prioritarios: list[str] = field(default_factory=list)
    mode: str = "extractivo"  # "llm" | "extractivo"

    def __post_init__(self) -> None:
        for k in VENEZUELA_KEYS:
            self.venezuela_intensivo.setdefault(k, [])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScrapeResult:
    """Salida estándar de cada scraper. Nunca lanza: los errores van a warnings."""

    source: str
    items: list[NewsItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fx_rates: dict[str, Any] = field(default_factory=dict)
    market_data: dict[str, Any] = field(default_factory=dict)


@dataclass
class DigestPayload:
    run_timestamp_vet: datetime
    run_slot: RunSlot
    fx_rates: dict[str, Any] = field(default_factory=dict)
    items: list[NewsItem] = field(default_factory=list)
    ai_summary: SummaryBlock = field(default_factory=SummaryBlock)
    chart_paths: list[Path] = field(default_factory=list)
    pdf_path: Path | None = None
    warnings: list[str] = field(default_factory=list)
    market_data: dict[str, Any] = field(default_factory=dict)
    fx_metrics: dict[str, Any] = field(default_factory=dict)

    def items_by_region(self, region: str) -> list[NewsItem]:
        return [i for i in self.items if i.region == region]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_timestamp_vet": self.run_timestamp_vet.isoformat(),
            "run_slot": self.run_slot,
            "fx_rates": self.fx_rates,
            "fx_metrics": self.fx_metrics,
            "market_data": self.market_data,
            "items": [i.to_dict() for i in self.items],
            "ai_summary": self.ai_summary.to_dict(),
            "chart_paths": [str(p) for p in self.chart_paths],
            "pdf_path": str(self.pdf_path) if self.pdf_path else None,
            "warnings": list(self.warnings),
        }
