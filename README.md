# Screener de Acciones (v2: estrategias)

Busca cada lunes las empresas del S&P 100 y del Nasdaq-100 que cumplen los 4 criterios:

| Criterio | Umbral | Fuente |
|---|---|---|
| PEG (PER forward ÷ crecimiento BPA esperado 5a) | ≤ 1,2 | Yahoo Finance |
| Crecimiento anual de ingresos (CAGR 10 años) | ≥ 8% | SEC EDGAR |
| Deuda neta / EBITDA (TTM) | < 1,5x | Yahoo Finance |
| ROCE medio 10 años (EBIT ÷ (activo − pasivo corriente)) | ≥ 18% | SEC EDGAR |

Todo es gratis y no usa créditos. Se ejecuta solo con GitHub Actions y el resultado se ve en una web de GitHub Pages.

## Archivos

| Archivo | Qué hace |
|---|---|
| `screener/screener.py` | Descarga los datos, calcula los criterios y guarda los resultados |
| `screener/config.json` | Umbrales y listas de respaldo de los índices. Para cambiar un criterio, edita aquí |
| `.github/workflows/screener-semanal.yml` | Lanza el script cada lunes a las 07:00 (hora de Ibiza) |
| `index.html` | El dashboard |
| `data/latest.json` | Resultado de la última semana (lo genera el script) |
| `data/history.json` | Resumen de todas las semanas |
| `data/snapshots/` | Copia completa de cada semana |

## Puesta en marcha

1. **Crear el repositorio** en GitHub (público, para poder usar GitHub Pages gratis).
2. **Subir todos los archivos** de esta carpeta, incluida la carpeta oculta `.github`.
3. **Añadir el secreto `SEC_USER_AGENT`** en Settings → Secrets and variables → Actions → New repository secret.
   Valor: tu nombre y tu email, por ejemplo `Jaume Screener tuemail@gmail.com` (la SEC lo exige).
4. **Dar permiso de escritura a Actions** en Settings → Actions → General → Workflow permissions → "Read and write permissions".
5. **Activar GitHub Pages** en Settings → Pages → Source: "Deploy from a branch" → Branch `main`, carpeta `/ (root)`.
6. **Lanzar la primera ejecución a mano** en Actions → "Screener semanal" → Run workflow (tarda unos 10–20 min).
7. **Abrir el dashboard** en https://jimmyper211.github.io/-screener-acciones/.

A partir de ahí se actualiza solo cada lunes.

## Limitaciones a tener en cuenta

- Yahoo Finance no es una API oficial: si algún lunes falla, el workflow sale en rojo y basta con relanzarlo.
- Las empresas que no presentan cuentas en la SEC con datos XBRL completos salen como N/D (no cumplen).
- La deuda total de Yahoo incluye arrendamientos, así que el criterio de deuda es algo más exigente que con solo deuda financiera.
- Es un filtro, no una recomendación de inversión.

## App privada (Cloudflare Worker + Access)

La web funciona como app instalable (PWA) en Android, iPhone y ordenador. El botón **Buscar ahora**
lanza la búsqueda desde la propia app: `functions/api/run.js` llama a GitHub con un token que solo
vive en Cloudflare, nunca en el navegador.

| Archivo | Qué hace |
|---|---|
| `manifest.webmanifest`, `sw.js`, `icons/` | Hacen la web instalable y que abra sin conexión con los últimos datos |
| `wrangler.jsonc`, `src/worker.js`, `.assetsignore` | Configuración del Worker de Cloudflare: sirve la app y las rutas `/api/*` |
| `functions/api/status.js` | Dice si hay una búsqueda en marcha |
| `functions/api/run.js` | Lanza una búsqueda manual (si no hay otra en marcha) |

Variables en el Worker (Settings → Variables and Secrets). `GITHUB_REPO` ya va en `wrangler.jsonc`:
- `GITHUB_REPO` = `jimmyper211/-screener-acciones`
- `GITHUB_TOKEN` (secreto) = token de GitHub *fine-grained* con acceso solo a este repo y permiso **Actions: Read and write**

## Usuarios: registro con email + código

- Pantalla de entrada propia: el usuario pone su email, recibe un código de 6 dígitos (caduca en 10 min) y entra. Sesión de 30 días.
- `REGISTRO_LIBRE=false`: los registros nuevos quedan **pendientes** hasta que un admin les da acceso desde **👥 Usuarios**.
- `ADMIN_EMAIL` (variable en Cloudflare): ese email entra siempre como administrador.
- Usuarios, códigos y sesiones se guardan en un Durable Object con SQLite (`src/usuarios.js`). Los códigos y sesiones se guardan solo como huella SHA-256.
- Emails enviados con **Resend** (`RESEND_API_KEY`, secreto en Cloudflare) desde `EMAIL_FROM` (dominio `mewbl.com` verificado en Resend).
- `/data/*` y `/api/*` exigen sesión; la página de la app es pública para poder mostrar la pantalla de entrada.

## Versión 2: estrategias

| Estrategia | Universo | Código |
|---|---|---|
| **Grandes QARP** (la de la v1) | S&P 100 + Nasdaq-100 | `screener/screener.py` |
| **Compounders de Javi** | Todas las empresas de NYSE + Nasdaq, 300 M – 10.000 M | `screener/compounders.py` |

- Criterios por defecto en `screener/estrategias.json`. En la app, **⚙️ Ajustar criterios** permite a cada usuario cambiarlos para su vista (se guardan en su dispositivo).
- `screener/run.py` lanza todas las estrategias (o la de `ESTRATEGIA`) y escribe `data/estrategias.json`.
- Datos por estrategia en `data/<id>/` (`latest.json`, `history.json`, `series.json`).
- Compounders usa la descarga masiva de la SEC (`companyfacts.zip`, ≈1 GB) y Yahoo solo para las que pasan el filtro amplio.
- Copia de seguridad de la v1: rama `v1-estable`.
