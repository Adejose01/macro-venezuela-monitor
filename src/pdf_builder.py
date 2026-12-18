"""Reporte PDF con reportlab (puro Python: corre en Windows y ubuntu-latest).

Orden fijo: Portada/Resumen → 1. Venezuela (Intensivo) → 2. Mundo → 3. Cripto
→ Anexos (fuentes y warnings).
Salida: output/reporte_macro_YYYYMMDD_AM.pdf | _PM.pdf
"""
from __future__ import annotations

import logging
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    CondPageBreak,
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src import fx_metrics
from src.models import (
    CATEGORY_LABELS,
    REGION_LABELS,
    VENEZUELA_KEY_LABELS,
    VENEZUELA_KEYS,
    DigestPayload,
    NewsItem,
)

log = logging.getLogger(__name__)

BRAND = colors.HexColor("#1F2A44")
ACCENT = colors.HexColor("#C8102E")
GREY = colors.HexColor("#5D6D7E")
CONTENT_WIDTH = A4[0] - 4 * cm


def safe(text: object) -> str:
    """Escapa XML y elimina caracteres fuera de WinAnsi (fuentes base de reportlab)."""
    s = str(text if text is not None else "")
    for src, dst in (("→", "->"), ("←", "<-"), ("≥", ">="), ("≤", "<="), ("−", "-")):
        s = s.replace(src, dst)
    s = s.encode("cp1252", "ignore").decode("cp1252")
    return escape(s)


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=base["Title"], textColor=BRAND, fontSize=24, leading=28),
        "subtitle": ParagraphStyle("st", parent=base["Normal"], textColor=GREY, fontSize=11, alignment=TA_CENTER),
        "h1": ParagraphStyle("h1", parent=base["Heading1"], textColor=ACCENT, fontSize=17, spaceBefore=6, spaceAfter=8),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], textColor=BRAND, fontSize=12.5, spaceBefore=8, spaceAfter=4),
        "body": ParagraphStyle("b", parent=base["BodyText"], fontSize=9.5, leading=13),
        "small": ParagraphStyle("s", parent=base["BodyText"], fontSize=8, leading=10, textColor=GREY),
        "cell": ParagraphStyle("c", parent=base["BodyText"], fontSize=8, leading=10),
    }


def _bullets(lines: list[str], st: dict[str, ParagraphStyle], empty: str = "Sin novedades relevantes en esta edición."):
    if not lines:
        return Paragraph(f"<i>{safe(empty)}</i>", st["small"])
    return ListFlowable(
        [ListItem(Paragraph(safe(x), st["body"]), leftIndent=10) for x in lines],
        bulletType="bullet",
        start="•",
        leftIndent=12,
    )


def _image(
    path: Path, max_width: float = CONTENT_WIDTH, max_height: float = 7.0 * cm
) -> Image | None:
    try:
        w, h = ImageReader(str(path)).getSize()
        scale = min(max_width / float(w), max_height / float(h))
        return Image(str(path), width=float(w) * scale, height=float(h) * scale)
    except Exception as exc:  # noqa: BLE001
        log.warning("No se pudo incrustar %s: %s", path, exc)
        return None


def _table_style(header_bg=BRAND) -> TableStyle:
    return TableStyle(
        [
            ("BACKGROUND", (0, 0), (-1, 0), header_bg),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F6F7")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#D5D8DC")),
        ]
    )


def _items_table(items: list[NewsItem], st: dict[str, ParagraphStyle]) -> Table | Paragraph:
    if not items:
        return Paragraph("<i>No hubo noticias nuevas que superaran el filtro editorial.</i>", st["small"])
    rows = [["Rel.", "Titular", "Categoría", "Fuente"]]
    for i in sorted(items, key=lambda x: x.relevance_score, reverse=True):
        title = f'<link href="{safe(i.url)}" color="#1F4E79">{safe(i.title)}</link>'
        rows.append(
            [
                str(i.relevance_score),
                Paragraph(title, st["cell"]),
                Paragraph(safe(CATEGORY_LABELS.get(i.category, i.category)), st["cell"]),
                Paragraph(safe(i.source), st["cell"]),
            ]
        )
    t = Table(rows, colWidths=[1.0 * cm, 10.2 * cm, 3.2 * cm, 2.6 * cm], repeatRows=1)
    t.setStyle(_table_style())
    return t


def _fx_table(payload: DigestPayload, st: dict[str, ParagraphStyle]) -> Table | None:
    rows = [["Indicador", "Valor", "Nota / Base"]]
    fx = payload.fx_rates
    metrics = payload.fx_metrics or {}
    for code in ("USD", "EUR", "CNY", "TRY", "RUB"):
        v = fx.get(code)
        if isinstance(v, (int, float)):
            note = ""
            var = fx.get(f"{code}_var_pct")
            if isinstance(var, (int, float)):
                note = f"Var. vs lectura previa: {var:+.2f}%"
            rows.append([f"Tasa oficial BCV {code}", f"{v:,.4f} Bs", note])
            if code in ("USD", "EUR"):
                cm_data = metrics.get(code) or {}
                for label, key in (("Var. MTD", "mtd"), ("Var. YTD", "ytd")):
                    m = cm_data.get(key)
                    if m:
                        rows.append([
                            f"{label} {code}",
                            f"{m['pct']:+.2f}% ({m['abs']:+.4f} Bs)",
                            f"Base: {m['base_date']} ({m['base_value']:,.4f} Bs)",
                        ])
                    else:
                        rows.append([f"{label} {code}", fx_metrics.NA_TEXT, "Sin fecha base en historial"])
    md = payload.market_data
    if isinstance(fx.get("USDT_VES"), (int, float)):
        note = ""
        if isinstance(fx.get("USDT_BCV_gap_pct"), (int, float)):
            note = f"Brecha vs BCV USD: {fx['USDT_BCV_gap_pct']:+.2f}% ({fx['USDT_BCV_gap_abs']:+.4f} Bs)"
        elif fx.get("USDT_VES_ads"):
            note = f"Mediana de {fx['USDT_VES_ads']} anuncios líquidos"
        rows.append(["Binance P2P (USDT/VES)", f"{fx['USDT_VES']:,.4f} Bs", note])
    if isinstance(md.get("IBC"), (int, float)):
        note = f"{md['IBC_var_pct']:+.2f}%" if isinstance(md.get("IBC_var_pct"), (int, float)) else ""
        rows.append(["IBC (BVC)", f"{md['IBC']:,.2f} pts", note])
    if len(rows) == 1:
        return None
    if fx.get("fecha_valor"):
        rows.append(["Fecha valor BCV", safe(fx["fecha_valor"]), ""])
    t = Table(rows, colWidths=[5.5 * cm, 5.0 * cm, 6.5 * cm])
    t.setStyle(_table_style(ACCENT))
    return t


def _bcv_metrics_bullets(payload: DigestPayload) -> list[str]:
    metrics = payload.fx_metrics or {}
    fx = payload.fx_rates
    lines: list[str] = []
    for code in ("USD", "EUR"):
        cur = fx.get(code)
        cm_data = metrics.get(code) or {}
        if not isinstance(cur, (int, float)) and not cm_data:
            continue
        cur_txt = f"{cur:,.4f} Bs" if isinstance(cur, (int, float)) else fx_metrics.NA_TEXT
        prev_txt = fx_metrics.format_var(cm_data.get("prev"))
        mtd_txt = fx_metrics.format_var(cm_data.get("mtd"))
        ytd_txt = fx_metrics.format_var(cm_data.get("ytd"))
        lines.append(
            f"BCV {code}: {cur_txt} | Previa: {prev_txt} | MTD: {mtd_txt} | YTD: {ytd_txt}"
        )
    if isinstance(fx.get("USDT_VES"), (int, float)):
        usdt_line = f"Binance P2P (USDT/VES): {fx['USDT_VES']:,.4f} Bs"
        if isinstance(fx.get("USDT_BCV_gap_pct"), (int, float)):
            usdt_line += (
                f" | Brecha vs BCV USD: {fx['USDT_BCV_gap_pct']:+.2f}% "
                f"({fx['USDT_BCV_gap_abs']:+.4f} Bs)"
            )
        lines.append(usdt_line)
    return lines


def _on_page(canvas, doc, header: str) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(GREY)
    canvas.drawString(2 * cm, 1.2 * cm, header)
    canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Página {doc.page}")
    canvas.setStrokeColor(ACCENT)
    canvas.setLineWidth(1.2)
    canvas.line(2 * cm, A4[1] - 1.3 * cm, A4[0] - 2 * cm, A4[1] - 1.3 * cm)
    canvas.restoreState()


def build_pdf(payload: DigestPayload, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = payload.run_timestamp_vet
    path = out_dir / f"reporte_macro_{ts:%Y%m%d}_{payload.run_slot}.pdf"
    st = _styles()
    s = payload.ai_summary
    charts = {p.name.split("_")[0]: p for p in payload.chart_paths}
    story: list = []

    # ---------------- Portada / Resumen ----------------
    story += [
        Spacer(1, 2.2 * cm),
        Paragraph("Macro Venezuela Monitor", st["title"]),
        Paragraph(
            safe(f"Edición {payload.run_slot} · {ts:%d/%m/%Y %H:%M} (hora de Venezuela)"), st["subtitle"]
        ),
        Spacer(1, 0.3 * cm),
        Paragraph(
            safe(
                f"Resumen: {'IA (LLM)' if s.mode == 'llm' else 'extractivo local'} · "
                f"{len(payload.items)} noticias filtradas · {len(payload.warnings)} avisos"
            ),
            st["subtitle"],
        ),
        Spacer(1, 0.9 * cm),
    ]
    fx_t = _fx_table(payload, st)
    if fx_t:
        story += [fx_t, Spacer(1, 0.6 * cm)]
    story += [Paragraph("Titulares prioritarios", st["h2"]), _bullets(s.titulares_prioritarios, st)]
    story += [
        Spacer(1, 0.5 * cm),
        Paragraph("Estructura del reporte", st["h2"]),
        Paragraph(
            safe("1. Venezuela (cobertura intensiva) → 2. Mundo (resumen ejecutivo) → "
                 "3. Cripto (solo alto impacto) → Anexos: fuentes y avisos."),
            st["body"],
        ),
        PageBreak(),
    ]

    # ---------------- 1. Venezuela ----------------
    ve_header: list = [Paragraph(safe(REGION_LABELS["venezuela"]), st["h1"])]
    if "bcv" in charts:
        img = _image(charts["bcv"], max_height=6.8 * cm)
        if img:
            ve_header += [Spacer(1, 0.25 * cm), img, Spacer(1, 0.5 * cm)]
    story.append(KeepTogether(ve_header))
    bcv_bullets = _bcv_metrics_bullets(payload)
    if bcv_bullets:
        story.append(
            KeepTogether(
                [Paragraph("Variaciones BCV (previa, MTD y YTD)", st["h2"]), _bullets(bcv_bullets, st)]
            )
        )
    for key in VENEZUELA_KEYS:
        story.append(
            KeepTogether(
                [Paragraph(safe(VENEZUELA_KEY_LABELS[key]), st["h2"]),
                 _bullets(s.venezuela_intensivo.get(key, []), st)]
            )
        )
    story += [
        Spacer(1, 0.45 * cm),
        CondPageBreak(5 * cm),
        Paragraph("Detalle de noticias · Venezuela", st["h2"]),
        Spacer(1, 0.15 * cm),
        _items_table(payload.items_by_region("venezuela"), st),
        PageBreak(),
    ]

    # ---------------- 2. Mundo ----------------
    story += [
        Paragraph(safe(REGION_LABELS["world"]), st["h1"]),
        Paragraph("Resumen ejecutivo", st["h2"]),
        _bullets(s.mundo_resumen, st),
        Paragraph("Detalle de noticias · Mundo", st["h2"]),
        _items_table(payload.items_by_region("world"), st),
        Spacer(1, 0.6 * cm),
    ]

    # ---------------- 3. Cripto ----------------
    story += [
        Paragraph(safe(REGION_LABELS["crypto"]), st["h1"]),
        Paragraph("Solo eventos sistémicos (BTC, ETH, stablecoins, ETFs, regulación)", st["small"]),
        _bullets(s.cripto_clave, st, empty="Sin eventos cripto de alto impacto en esta edición."),
        Paragraph("Detalle de noticias · Cripto", st["h2"]),
        _items_table(payload.items_by_region("crypto"), st),
        PageBreak(),
    ]

    # ---------------- Anexos ----------------
    anexos_header: list = [Paragraph("Anexos · Fuentes y avisos", st["h1"])]
    if "distribucion" in charts:
        img = _image(charts["distribucion"], max_height=6.8 * cm)
        if img:
            anexos_header += [Spacer(1, 0.25 * cm), img, Spacer(1, 0.55 * cm)]
    story.append(KeepTogether(anexos_header))
    sources = sorted({i.source for i in payload.items})
    story += [
        KeepTogether(
            [
                Paragraph("Fuentes consultadas en esta edición", st["h2"]),
                _bullets(sources, st, empty="Ninguna fuente aportó noticias nuevas."),
            ]
        ),
        Spacer(1, 0.35 * cm),
        KeepTogether(
            [
                Paragraph("Avisos del pipeline (warnings)", st["h2"]),
                _bullets(payload.warnings, st, empty="Sin avisos: todas las fuentes respondieron correctamente."),
            ]
        ),
        Spacer(1, 0.5 * cm),
        Paragraph(
            "Documento generado automáticamente con fines informativos. No constituye recomendación de inversión.",
            st["small"],
        ),
    ]

    header = f"Macro Venezuela Monitor · {ts:%d/%m/%Y} · Edición {payload.run_slot}"
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title=f"Reporte macro {ts:%Y-%m-%d} {payload.run_slot}",
        author="macro-venezuela-monitor",
    )
    doc.build(
        story,
        onFirstPage=lambda c, d: _on_page(c, d, header),
        onLaterPages=lambda c, d: _on_page(c, d, header),
    )
    return path
