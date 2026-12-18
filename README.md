# macro-venezuela-monitor

Boletín macroeconómico automático (Python 3.12) con **jerarquía editorial fija**:

1. **VENEZUELA (intensivo)**: BCV (tasas, encaje, intervención, liquidez), BVC (acciones, IBC, hechos relevantes), reformas fiscales/tributarias/SENIAT, política monetaria y economía real.
2. **MUNDO (ejecutivo)**: Fed/BCE, inflación/empleo EE.UU., commodities/energía y macro global.
3. **CRIPTO (solo alto impacto)**: BTC, ETH, stablecoins (USDT/USDC), flujos ETF y regulación.

Filtro anti-ruido: descarta política vacía, declaraciones partidistas, chismes y cobertura electoral sin impacto económico. Corre a las **9:00 AM y 7:00 PM hora de Venezuela** con GitHub Actions, genera gráficos (300 DPI) y un PDF, y envía el resumen + PDF por Telegram.

## Estructura

```
.github/workflows/digest.yml   # cron 13:00 y 23:00 UTC + workflow_dispatch
src/models.py                  # Contrato de datos: NewsItem, SummaryBlock, DigestPayload
src/scrapers/__init__.py       # HTTP robusto (UA, timeouts, retries/backoff), RSS y filtro editorial
src/scrapers/bcv.py            # Tasas oficiales y comunicados BCV
src/scrapers/bvc.py            # Bolsa de Valores de Caracas
src/scrapers/banca_negocios.py # Banca y Negocios (economía, banca, SENIAT)
src/scrapers/bloomberg.py      # Bloomberg / Bloomberg Línea (RSS)
src/scrapers/reuters.py        # Reuters (vía RSS de Google News)
src/scrapers/crypto.py         # CoinDesk / Cointelegraph / The Block (filtrado)
src/ai_summary.py              # LLM OpenAI-compatible (Gemini/OpenAI) + fallback extractivo
src/charts.py                  # matplotlib 300 DPI -> output/charts/
src/pdf_builder.py             # reportlab -> output/reporte_macro_YYYYMMDD_AM|PM.pdf
src/telegram_sender.py         # sendMessage + sendDocument (o preview en consola)
src/main.py                    # Orquestador y CLI
```

## Prueba local en Windows (PowerShell)

```powershell
cd macro-venezuela-monitor
py -3.12 -m venv .venv            # o: python -m venv .venv
.\.venv\Scripts\Activate.ps1      # si falla: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
Copy-Item .env.example .env       # edita tus claves (opcional para pruebas)

# Prueba segura: no envía Telegram, no usa LLM, no persiste estado
python -m src.main --dry-run --no-llm --slot AM

# Con LLM (requiere LLM_API_KEY en .env), sin enviar
python -m src.main --dry-run --slot PM

# Ejecución real (envía a Telegram y guarda .state/seen_hashes.json)
python -m src.main
```

Salidas: `output/reporte_macro_YYYYMMDD_AM.pdf`, `output/charts/*.png`, `output/digest_*.json`.

### Flags CLI

| Flag | Efecto |
|---|---|
| `--dry-run` | No envía a Telegram (imprime el mensaje) y no persiste estado |
| `--no-llm` | Resumen extractivo local (Venezuela → Mundo → Cripto). Se activa solo si falta `LLM_API_KEY` o falla la API |
| `--slot AM\|PM` | Edición. Por defecto: AM antes de las 14:00 VET, PM después |
| `--ignore-seen` | No filtra noticias ya enviadas (útil para pruebas repetidas) |
| `-v` | Logs DEBUG |

## Robustez

- Cada fuente usa User-Agent realista, timeouts `(8s, 20s)` y reintentos con backoff exponencial (429/5xx).
- Si una fuente cae: fallback a RSS (Google News) o lista vacía + warning. **El pipeline nunca se cae por una fuente.**
- BCV: si su certificado TLS falla, reintenta sin verificación y lo deja anotado en warnings.
- Deduplicación por `hash_id` (titular normalizado) en `.state/seen_hashes.json` (retención 21 días). Historial de tasas en `.state/fx_history.json` para el gráfico de variación.
- Los warnings aparecen en consola, en el anexo del PDF y como contador en Telegram.

## GitHub Actions

`.github/workflows/digest.yml`:

- `cron: "0 13 * * *"` (9:00 AM VET) y `cron: "0 23 * * *"` (7:00 PM VET) + `workflow_dispatch` (slot, dry_run, no_llm).
- Cache de pip (`setup-python`) y de `.state/` (`actions/cache` restore/save con `restore-keys`).
- Sube `output/*.pdf` (y el JSON) como artifact de respaldo (30 días).

Configura en **Settings → Secrets and variables → Actions**:

| Tipo | Nombre | Ejemplo |
|---|---|---|
| Secret | `TELEGRAM_BOT_TOKEN` | `123456:ABC...` |
| Secret | `TELEGRAM_CHAT_ID` | `-1001234567890` |
| Secret | `LLM_API_KEY` | clave Gemini u OpenAI |
| Variable | `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| Variable | `LLM_MODEL` | `gemini-2.5-flash` |

> Los cron de GitHub pueden retrasarse algunos minutos en horas pico. Sin secrets el workflow igual corre (resumen extractivo + preview en log + artifact PDF).

## Aviso

Contenido informativo generado automáticamente; no constituye recomendación de inversión.
