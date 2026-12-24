# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Permissions

You have full autonomy to execute commands in this repo. The project settings (`.claude/settings.json`) pre-approve all common tools so you will NOT be prompted for permission. Just do it.

**What you can do freely (no permission prompts):**
- **Git:** `git add`, `git commit`, `git push origin main`, `git status`, `git diff`, `git log` — commit and push directly to `main`. No PR workflow. Single developer repo.
- **Python:** `python`, `python -m pipelines.*`, `python scripts/run_pipeline.py`, `pip install`
- **Streamlit:** `streamlit run dashboard_v2/app.py`
- **File operations:** Read, Write, Edit, Glob, Grep — all pre-approved
- **Shell:** `ls`, `cat`, `head`, `tail`, `grep`, `find`, `wc`, `rm`, `mv`, `mkdir`, `echo`

**Conventions:**
- Always include `Co-Authored-By: Claude Opus 4.7 <noreply@anthropic.com>` in commit messages.
- Never commit `.env`, `users.yml`, `*.pem`, or any file matched by `.gitignore`.
- **This repo is PUBLIC.** Never commit personal data of identifiable people (employee names, commissions, salaries), exports with internal figures, Sixt documents covered by the datashare agreement, or customer data. All of that goes in **`docs/private/`**, which is gitignored (see `docs/private/README.md`). When in doubt, put it there.
- When a task is done, commit + push without asking "should I commit?" — just do it.
- If you need to run `silver.build` or the pipeline, tell the user it'll take ~13 min and run it.

## Stack

**Supabase Postgres** (Pro plan, Micro compute) + **Medallion architecture** (Bronze → Silver → Gold) + **Streamlit** (dashboard, hosted on Streamlit Community Cloud). Source: Sixt Redshift Data Exchange (mandant 409) via SSH tunnel + `redshift-connector`. Orchestration: plain Python + psycopg2/SQLAlchemy (no dbt). Repo is public on GitHub.

### Connection pooler routing (CRITICAL)

Supabase exposes two poolers — use the right one for the workload or you'll cause `ECHECKOUTTIMEOUT` errors:

- **Pipeline / silver builds → Session pooler (port `5432`)** — long-running transactions, persistent settings (`statement_timeout`, `search_path`)
- **Streamlit dashboard → Transaction pooler (port `6543`)** — many short queries, connections returned to pool after each transaction

Both Streamlit secrets and `.env` should use port `6543` for the dashboard, `5432` for the pipeline. If you ever see `ECHECKOUTTIMEOUT after 15000ms in Session mode` on the dashboard, the secret is pointing at port 5432 (wrong pooler).

## How to run

Desarrollo en 2 PCs: git pull al empezar, commit + push al terminar; el repo va fuera de OneDrive.

```powershell
# Full pipeline: bronze incremental + TRM + silver rebuild (~16 min total)
python scripts/run_pipeline.py

# Or step by step:
python -m pipelines.bronze.incremental       # ~3 min (only new/changed rows)
python -m pipelines.bronze.external_trm      # ~5 sec (TRM oficial Banrep)
# En la VM la TRM la carga trust-trm.timer (07:00, 12:00 y 18:30 COT, scripts/run_trm_vm.sh,
# log en logs/trm.log) desde 2026-12-02: el cron de GitHub (refresh-trm.yml, respaldo) se
# atrasaba horas o se saltaba y el 2-dic el dashboard amanecio sin la TRM del dia.
python -m pipelines.silver.build             # ~13 min (full rebuild of silver)

# Full bronze reset (rare — only if watermarks are corrupt):
python scripts/run_pipeline.py --full

# Dashboard locally:
streamlit run dashboard_v2/app.py
```

Production dashboard: hosted on Streamlit Community Cloud, auto-deploys from `main` on push. Data lives in Supabase — no local files needed in prod.

**Gotcha de deploy (2026-10-02):** tras un push, Streamlit Cloud recarga las páginas pero puede seguir sirviendo la versión VIEJA de un módulo de `components/` ya importado (queda en `sys.modules`). Página nueva + módulo viejo = `KeyError`/`AttributeError` que en local no se reproduce. Arreglo inmediato: *Manage app → Reboot app*. Prevención: `components/presupuesto.py` tiene `API_VERSION` y las páginas 10/11 lo recargan si es menor a `P_API_REQUERIDA` — **subir ambos números** cuando cambie lo que las páginas esperan del módulo.

## Architecture

```
Sixt Redshift ──SSH tunnel──> pipelines/bronze/ ──> Supabase bronze schema
                                                         │
datos.gov.co (TRM) ──HTTP──> pipelines/bronze/           │
                              external_trm.py ──>        │
                                                         ▼
                              pipelines/silver/build.py ──> Supabase silver schema
                                                                │
                              dashboard_v2/ (Streamlit) ◄───────┘
                                    │
                              operational.invoices (form writes)
```

### Schemas in Supabase

- **bronze**: raw mirror of Sixt Redshift datashare. Same column names. ~20 tables. `ctrl_extraction_log` tracks watermarks.
- **silver**: governed model. `dim_*`, `fact_*`, `vw_*` (materialized as TABLEs, not VIEWs). All business logic lives here via `pipelines/silver/build.py`.
- **operational**: data Trust captures (invoice form). `operational.invoices` written by dashboard Facturas page.

### Secrets resolution

`scripts/get_secret.py` provides `get_secret(key)` that checks (in order):
1. `st.secrets[key]` (Streamlit Cloud)
2. `os.environ[key]` (GitHub Actions / system env vars)
3. `.env` file via python-dotenv (local dev)

### Connection handling (Supabase pooler quirks)

Supabase's Session pooler ignores `-c options` in the libpq connection string. All search_path and statement_timeout settings must be applied via explicit SQL:
- Dashboard: `SET search_path TO silver, operational, public` runs inline before every `load_query()` call.
- Silver build: `SET LOCAL statement_timeout = 0` runs inside every `_exec()` transaction.
- TRM Hoy queries use `(NOW() AT TIME ZONE 'America/Bogota')::date` — Supabase runs UTC, Colombia is UTC-5.

## Key files

| File | Purpose |
|---|---|
| `pipelines/_common.py` | All connections (Redshift SSH tunnel + Supabase SQLAlchemy engine). Central `get_engine(schema)`. |
| `pipelines/silver/build.py` | **All silver business logic.** One function per materialized view. ~1500 lines. `main()` calls them in dependency order. |
| `pipelines/silver/ddl/*.sql` | DDL for dim/fact tables (01_dim, 02_fact, 03_tramo2 operational, 04_views). Run by `build.py` first. |
| `dashboard_v2/components/common.py` | Dashboard helpers: `load_query()`, `execute_write()`, `apply_trm()`, `get_trm_hoy()`, formatters. |
| `dashboard_v2/components/auth.py` | Multi-user auth with role-based page + branch restrictions. Reads from `st.secrets["users"]` (prod) or `config/users.yml` (dev). |
| `dashboard_v2/components/filters.py` | Sidebar filters (sede, dates, moneda, ACRISS, canal). Branch-locks for `sede` role users. |
| `dashboard_v2/config/users.yml` | User credentials with bcrypt hashes. **Gitignored.** Template: `users.yml.example`. |
| `scripts/setup_postgres.sql` | One-time Supabase bootstrap (schemas, `ctrl_extraction_log`, `operational.invoices`). |
| `scripts/run_pipeline.py` | Top-level orchestrator. Handles SSH key materialization from env vars for GitHub Actions. |
| `.github/workflows/refresh.yml` | Cron 3x daily (06/12/18 COT). Self-hosted runner. Not yet activated. |

## Silver views (source-of-truth)

| View | Granularity | Purpose |
|---|---|---|
| `vw_rentals_full` | 1 row / rental | 360-degree rental view. 80+ columns. Base for everything. |
| `vw_rentals_detail` | 1 row / charge | Per-charge with rental context. Includes `prepagado_cargo_usd` / `counter_cargo_usd` per-charge split and `bucket_pago` / `canal_cobro_tarifa`. |
| `vw_rentals_resumen` | 1 row / rental | Commercial summary: tarifa + adicionales + totals. Includes `prepagado_usd` / `counter_usd` (net after discounts). |
| `dim_trm_diaria` | 1 row / calendar day | Official Banrep TRM COP/USD. Expanded from bronze `external_trm_diaria`. |
| `vw_cierre_diario_sede` | 1 row / branch × day | Daily operational KPIs (handovers, returns, revenue, occupancy). |
| `vw_kpi_anual` | 1 row / year | Annual KPIs. Dashboard v3. |
| `vw_demanda_anual` | 1 row / year | Demand: served % + cancel rate by cause. Dashboard v3. |
| `vw_utilizacion_sede_categoria_mes` | 1 row / month × branch × ACRISS | Monthly utilization. Dashboard v3. |
| `vw_flota_segmento_anual` | 1 row / year × branch × ACRISS | Fleet mix evolution. Dashboard v3. |
| `vw_disponibilidad_vehiculo_dia` | 1 row / vehicle × day | Vehicle availability grid. Current month +/- 1 month. Manual > rental > reservation > default. |
| `vw_charges_ra_enriched` | 1 row / charge (VIEW) | Counter charges with code decode + 3 currencies. |
| `vw_charges_rs_enriched` | 1 row / charge (VIEW) | Reservation charges with code decode. |
| `fact_comision_dia` | 1 row / contract × día efectivo | Base comisionable prorrateada por día 24h. Alimenta las comisiones de Cargos Granular. Ver hard rule 13. |
| `gold_carro_dia` | 1 row / placa × día | **Capa gold.** Ocupación ácida (rentado vs flota), revenue/RPD por ciudad, prorrateado 24h, desde 2024. **Flota = roster activo de `bronze.fleet_shop_ve_fct_vehicles_current`** (defleeted afuera). **Sede por UBICACIÓN REAL día a día** via timeline de contratos: los **traslados** (`rate_type_level3_aknm='Internal Products'`) mueven el carro; un carro que se traslada a mitad de mes reparte sus días entre sedes. Flota por sede = flota-días/días (promedio; las placas distintas doble-cuentan traspasos). **GRANO SEGMENTO (v4, 2026-08-30):** los días rentados y el revenue se atribuyen a la **placa real de cada tramo** (`silver.fact_rental_vehicles`, contrato × `rvnc_hser`), NO a la placa del header — un contrato puede cambiar de carro a mitad de renta y antes (v3) el carro inicial se llevaba todos los días. Revenue por día = neto/N con N = suma de días 24h de todos los segmentos. Requiere el fix de PK de `ra_fct_rental_vehicles` (incluye `rvnc_hser`, ver hard rule 16). USD + COP (TRM Banrep del día de entrega). **`tar_usd`/`tar_cop` = tarifa pura (cargo `T`, lado RENTAL_COUNTER) prorrateada por día** (desde 2026-09-21; ~73% del neto) — alimenta el **Presupuesto** (rentas de carro sin adicionales/coberturas/tax); `adi_usd`/`adi_cop` siguen en 0. Construida por `build_gold_carro_dia` (SQL **v7**, 2026-10-05). **Revenue/tarifa por día = valor ÷ días de la duración COMPLETA** (`n_full`, 2026-11-21: tramo abierto → devolución programada del header o hoy si ya se pasó); los días rentados emitidos y la ocupación siguen siendo los transcurridos (sin cambios). Meses cerrados −0,2% a −0,5%, mes en curso −10% (era inflación). **v7:** (a) un tramo sin devolución (centinela 1899) se cierra en la menor de: devolución del header, próxima entrega del mismo carro, próximo tramo del contrato — antes se estiraba siempre hasta hoy y 9 tramos de 2023-2025 dejaban carros "rentados" años en la sede de un contrato viejo (LFN509); (b) **la devolución en otra sede mueve el carro** (antes solo traslados/nuevas entregas), así que tras una renta de ida queda donde lo devolvieron (NPN023, NVY873). Revenue/tarifa totales idénticos, −1.177 días rentados fantasma (−2,5%), ocupación por ciudad cambia (sep-2026 Pereira 55,2%→47,6%, Bogotá 56,3%→58,9%). Alimenta `9_Analitica` y `10_Presupuesto`. |
| `fact_cobro_contrato` | 1 row / contract | **Quién cobra la plata** (desde 2026-10-29): `anticipado_usd` (pagado por un tercero por adelantado y a reclamar: prepago web Sixt, mayorista con tarjeta corporativa `CC`, voucher de agencia `FC`/voucher, `AI`) vs `counter_usd` (cobrado en la sede), USD **con IVA**, `origen_anticipado`, `regla`, `revisar`/`motivo_revision`, `es_no_show`. Fuente: pagador MAIN/SECONDARY del header (`rntl_revenue_*_rental` + `rntl_tax_*_rental`, forma de pago `rntl_payment_type(_s)_code`: FE = counter; CC/FC/AI = tercero) + prepago y voucher de la reserva. **En la reserva la moneda local es USD** (`rsrv_prepaid_value_local`/`rsrv_voucher_value_local` en USD; sin sufijo = EUR). Regla main (revisada con la dirección 2026-10-30 y 2026-11-05): CC/AI/**FC → todo el main** (el voucher no topa); **voucher de agencia → MIN(main, voucher) aunque el contrato diga FE**, el resto counter (2026: 12 contratos FE con voucher, casi todos Travelperk; ej. 9524178852); **FE sin voucher → todo counter aunque la reserva venga prepagada** (le cambiaron la forma de pago en el counter); **prepago → el prepago COMPLETO** (2026-11-05), si el contrato es mayor la diferencia son extras del counter; resto → counter. Si el contrato quedó MENOR que el prepago (descuento que compensa — los cargos brutos suman exactamente el prepago — o devolución anticipada) el anticipado sigue siendo el prepago y la diferencia va en `exceso_prepago_usd` (tolerancia 5 centavos): 9523810630 prepago 409,31 vs contrato 329,32; 9524197397 958,99 vs 563,49. En esas filas anticipado + counter = total + exceso; `total_usd` sigue = Cierre Diario. 2026: 5 contratos, 1.789 USD. `revisar` = reserva con flag de prepago sin valor. Validado 2026: main+secondary = total en el 100%, total = Cierre Diario al centavo. **NO reemplaza `prepagado_cargo_usd`** de `vw_rentals_detail`: aquel responde "¿venía en la reserva?" (base de comisiones y Cierre Diario) y marcaba como prepagados 772 mil USD de 2026 que se pagaron en counter (reservas web con pago en counter). Incluye los no-shows prepagados (`es_no_show`, sin placa) pero la página 12 **no los muestra** (decisión de la dirección). Alimenta `12_Cobro_Anticipado`. |
| `gold_tarifa_dia` | 1 row / fecha × sede | **Capa gold** (2026-11-21). Tarifa pura (cargo `T`, RENTAL_COUNTER, sin no-shows) prorrateada 24h+gracia sobre la duración **COMPLETA** del contrato (programada si sigue abierto, como `fact_comision_dia`), con los días FUTUROS de las rentas abiertas y `tar_abierto_usd/cop` = la parte de contratos abiertos. Se creó porque `gold_cargo_dia` repartía una renta abierta solo sobre los días transcurridos e inflaba el mes en curso (nov-2026 al día 20: +11% Bogotá, +22% Medellín aeropuerto, +39% Cartagena). **Desde 2026-11-21 `gold_cargo_dia` y `gold_carro_dia` usan la MISMA regla** (abierta → devolución programada, o hoy si ya se pasó; se emiten solo días ≤ hoy) y `gold_cargo_dia` T = `gold_tarifa_dia` día a día. Alimenta `14_Metas_Sede`. |
| `gold_cargo_dia` | 1 row / fecha × sede × código | **Capa gold.** Cargos por código prorrateados 24h+gracia (todos los períodos = ingreso completo). **Divisor = duración COMPLETA del contrato** (2026-11-21; antes los días transcurridos: una renta abierta cargaba todo su valor en los días pasados y una semana ya cerrada cambiaba cada noche — Bogotá semana 1-8 nov: Analítica 7.980,63 vs Metas 7.778,35; ahora iguales). Meses cerrados −0,8% a +0,3% (rentas largas). **Solo `fuente_cargo='RENTAL_COUNTER'`** (fix 2026-09-02): `vw_rentals_detail` es un UNION ra+rs; sin ese filtro el desglose en USD se duplicaba ~2× para contratos prepagados (el arm `RESERVA_ONLINE` trae el cargo completo en USD pero COP~0, por eso solo se veía en dólares). Cierre Diario y Cargos Granular ya filtraban así; gold_cargo_dia se lo saltaba. Ahora el desglose cuadra con el KPI de revenue dentro del ~2% (bruto por código vs neto). USD + COP (TRM del día de entrega). Alimenta el desglose de `9_Analitica`. |

Static seeds (skip rebuild if already populated):
- `dim_dates` — calendar 2020-2030, skips if row count matches expected.
- `dim_charge_types` — 30 charge code mappings, skips if already ≥ 30.

## Authentication & authorization

Multi-user system with two roles:
- **admin**: sees all pages, all branches. User: `trust_admin`.
- **sede**: sees only Cierre Diario + Facturas. Locked to their branch. Branch selector disabled.

Credentials stored as bcrypt hashes in `dashboard_v2/config/users.yml` (local dev, gitignored) and `st.secrets["users"]` (Streamlit Cloud). Auth module: `dashboard_v2/components/auth.py`.

Every page calls `require_auth()` + `require_page("X_PageName")` at the top.

**Usuarios en prod:** viven en los secrets de Streamlit Cloud como tablas TOML `[users.<username>]` con `password_hash` (bcrypt), `role` (`admin`/`sede`), `branches` y `pages`. `branches` tiene que ser el **nombre exacto de la sede en Sixt** (`dim_branches.brnc_name`). **Fail-closed (2026-10-19):** en todo el dashboard una lista de sedes vacía significa "todas"; un usuario de sede cuya sede no se reconoce quedaba con la lista vacía y **veía todas las sedes** (`sixt_santamarta`, con una sede que no existe en Sixt, veía 152 filas de las 5 sedes en Cierre Diario). Ahora `render_sidebar_filters` le pasa un código imposible (`-1`) y un aviso: no ve nada.

**Alta de una sede nueva** (hecho para Cartagena, `CARTAGENA AIRPORT RAFAEL NUNEZ`, brnc 49513, abierta 2026-09-09):
1. Datos: bronze trae todas las sedes del mandante 409, no hay que tocar el pipeline. `get_sedes()` lista las sedes activas y reservables de `dim_branches` + las que tienen contratos, así que la sede aparece en el filtro aunque todavía no tenga rentas.
2. Presupuesto: agregar la ciudad a `SEDE_ORDER`/`SEDE_NICE` en `components/presupuesto.py` (si no matchea cae en "OTRA" y queda fuera) y subir `API_VERSION`/`P_API_REQUERIDA`.
3. Cargos Granular: agregarla a `SEDES_CONOCIDAS` (metas por sede).
4. Usuario: bloque `[users.sixt_<sede>]` en los secrets de Streamlit Cloud, `role = "sede"`, `branches` = nombre exacto de Sixt, `pages = ["1_Cierre_Diario", "6_Facturas", "7_Disponibilidad_Flota"]`. Hash: `python -c "import bcrypt; print(bcrypt.hashpw(b'CLAVE', bcrypt.gensalt()).decode())"`.

## Prepay/counter charge split (critical business logic)

For each `fact_charges_ra` row (counter contract), LEFT JOIN to `fact_charges_rs` (reservation) by `(rsrv_resn, inty, chco)` — **NOT by pos** (positions shift when counter inserts charges in the middle). The rs value = prepagado, the delta (ra - rs) = counter.

This unified rule covers:
- **Wholesalers** (CarTrawler): M-inty charges match rs → prepagado; S-inty charges have no rs → counter.
- **Sixt Prepago direct** (Priceline): ALL charges are M-inty, but rs only has a subset → per-charge split, with MIXTO labels for partial matches.

Implemented in `build_rentals_detail` (CTE `prepay_lookup`). Aggregated in `build_rentals_resumen` as `prepagado_usd` / `counter_usd` (net of discounts: `SUM(prepagado_cargo) - descuento_main`).

## Konr rule (charge versioning)

Sixt corrects contracts by inserting a new "wave" of charges with `konr+1` and **omitting** positions that no longer apply. The valid position set is: `(inty, pos)` whose `MAX(konr)` equals the `MAX(konr)` global of the contract. Implemented in `vw_charges_ra_enriched`, `vw_charges_rs_enriched`, `vw_rentals_detail`, and `vw_rentals_full`.

### Limitacion conocida y aceptada: konr x mser

La regla calcula el `MAX(konr)` por `(mvnr, inty, pos)`, **sin considerar `chra_mser`** (el periodo, ver hard rule 14). Cada periodo lleva su propia historia de correcciones, asi que un periodo puede quedarse en `konr = 1` mientras otro llego a `konr = 2`. La regla mira el maximo global del contrato y **descarta los periodos que no lo alcanzan**.

**Decision (2026-08-26): NO se corrige.** Afecta 3 contratos en todo el historico, ninguno reciente:

| Contrato | Entrega | Dias | Silver | Sixt (`rntl_revenue_rental`) | Pierde |
|---|---|---|---|---|---|
| `9482887066` | 2022-02-13 | 56 | 1.301,60 USD | 2.603,20 USD | 1.301,60 USD |
| `9490719699` | 2023-01-09 | 56 | 1.478,15 USD | 2.189,58 USD | 711,43 USD |
| `9503654690` | 2024-02-22 | 67 | 1.092,67 USD | 2.879,55 USD | 1.786,88 USD |

Los tres son rentas largas (56-67 dias) que se extendieron. **Cero contratos afectados en 2025 y 2026, cero impacto en comisiones.** Tocar la regla konr implicaria revalidar las 4 vistas que la implementan sobre 13.898 contratos, y el costo supera el beneficio.

Nota: en `9490719699` y `9503654690` parte de la diferencia es el descuento del contrato (213,31 y 474,31 USD), porque la suma de cargos es bruta y `rntl_revenue_rental` es neta. El resto si es periodo perdido.

**El arreglo, si algun dia hace falta:** bajar el grano a `MAX(konr) per (mvnr, inty, pos, mser)`. No debilita la regla — sigue siendo full restatement, solo que evaluado por periodo.

**Como detectar si vuelve a pasar** (ligero, correr si aparece un descuadre con COBRA en un contrato largo):

```sql
-- Posiciones donde conviven varios periodos Y varias correcciones.
-- Si devuelve filas con fecha reciente, revisar ese contrato a mano.
SELECT c.chra_mvnr, c.chra_inty, c.chra_pos,
       COUNT(DISTINCT c.chra_mser) AS periodos,
       COUNT(DISTINCT c.chra_konr) AS correcciones,
       MAX(r.rntl_handover_datm)::date AS entrega
FROM bronze.rent_shop_ch_fct_ra_charges_franchise c
JOIN bronze.rent_shop_ra_fct_rentals_vwt_franchise r
  ON r.rntl_mvnr = c.chra_mvnr AND r.mndt_code = 409
WHERE c.mndt_code = 409
GROUP BY 1, 2, 3
HAVING COUNT(DISTINCT c.chra_mser) > 1 AND COUNT(DISTINCT c.chra_konr) > 1
ORDER BY entrega DESC;
```

## Operating safely — Supabase IO budget awareness

**On Pro plan with Micro compute**, the database has a finite daily IO budget:

| Metric | Value |
|---|---|
| Baseline IO bandwidth | 87 Mbps (always available) |
| Burst IO bandwidth | 2,085 Mbps (24x baseline) |
| Daily burst budget | **30 minutes total per day** |
| Reset | Rolling 24-hour window (mostly refilled by next morning) |

When the burst budget is exhausted, the DB falls back to baseline 87 Mbps. The dashboard still works (~98% cache hit rate means tiny disk reads), but heavy operations slow dramatically.

### What burns the budget (in order)

1. **Silver build** (DROP+CREATE 30+ tables) — ~5-10 min of burst per run = ~15-30% of daily budget
2. **Bronze incremental** with large changes — ~2-5 min of burst per run = ~7-15%
3. **Ad-hoc heavy queries** (multi-CTE scans, no LIMIT, large GROUP BY) — varies, can be massive
4. **Failed pipeline + retry combo** — doubles IO consumption for same data
5. **Dashboard usage** — negligible (mostly cached)

### Pipeline safety rules

- **Run pipelines on a schedule** (06:00 + 20:00 COT recommended for 2/day, or 06/13/20 for 3/day)
- **Avoid manual runs during business hours** (08:00-18:00 COT) unless necessary
- **If pipeline runs > 55 minutes, kill it and restart** — Supabase pooler/network blips can leave it stuck; the watermark system makes restarts cheap. El watchdog de la VM corta a los **3300s** (`PIPELINE_TIMEOUT_SEC`) y systemd a los **3600s** (`TimeoutStartSec`). Historia: 1200s → 1680s (2026-10-03) → 3300s (2026-10-14). Bronze varía 377–1.633s según la carga de Redshift; silver ~205s en la VM (gold_carro_dia v7 ~162s). **SIGALRM no interrumpe una query en curso**, así que el margen watchdog→systemd debe superar la query más larga (~180s): el 12-oct systemd (1800s) mató el proceso antes que el watchdog. **Tablas gold con swap** (`_swap_table` en `build.py`): se construyen en `<tabla>__nuevo` y se intercambian al final en una transacción, así que un corte a mitad ya no deja el dashboard sin `gold_carro_dia` (pasó el 12 y el 14-oct).
- **Never retry a failed pipeline immediately** — investigate first, otherwise you double the IO cost
- **Don't combine pipeline + heavy ad-hoc analysis on the same day** — that's how budget gets depleted

### Ad-hoc query safety rules

When the user asks for diagnostic/exploration queries, default to lightweight patterns:

- Always include `LIMIT` while iterating (e.g., `LIMIT 100`)
- Always add date filters when scanning fact tables: `WHERE fecha BETWEEN '2026-03-01' AND '2026-03-31'`
- Run `EXPLAIN ANALYZE` first if a query looks expensive
- If the user will re-run a query weekly/monthly, **save it as a silver view** instead of running it ad-hoc
- After a heavy debugging session (>5 multi-CTE queries), pause before running more — IO budget is shared
- A "few lines of SQL" can do massive work — text length ≠ execution cost

### How to check IO health

**Supabase UI (authoritative):**
- Project Settings → Compute and Disk → see "Disk IO consumed per day" chart
- Bars at <50% = healthy, >75% = use ad-hoc queries sparingly, 100% = budget depleted (baseline only until reset)

**Postgres SQL:**
```sql
-- Cache hit ratio (>95% = excellent, low disk IO)
SELECT ROUND(100.0 * sum(heap_blks_hit) /
       NULLIF(sum(heap_blks_hit) + sum(heap_blks_read), 0), 2) AS cache_hit_pct
FROM pg_statio_user_tables WHERE schemaname = 'silver';

-- Currently running heavy queries
SELECT pid, now() - query_start AS duration, LEFT(query, 100)
FROM pg_stat_activity WHERE state != 'idle' AND now() - query_start > interval '5 seconds';

-- Top historic disk-readers (since last stats reset)
SELECT LEFT(query, 100), calls, shared_blks_read
FROM pg_stat_statements WHERE shared_blks_read > 0
ORDER BY shared_blks_read DESC LIMIT 10;
```

### When IO budget is depleted

1. Dashboard still works fine (cache hit rate ~98%)
2. **Do not run more pipelines** until budget refills
3. **Do not run heavy ad-hoc queries** — they'll queue and crawl
4. Light queries (single-row lookups, indexed filters, TRM update) are safe
5. Budget refills overnight — fully reset by next morning typically

### Incident reference: 2026-06-05

- Failed 11-hour pipeline run + successful retry + silver rebuild + COBRA debugging queries combined = 100% budget depletion
- Cascade: project marked "unhealthy" → Supabase restarted instance → statement timeouts → dashboard timed out
- Resolution: upgraded to Pro + Micro compute, switched dashboard to Transaction pooler (6543), ran ANALYZE on silver tables
- Lesson: **the pipeline alone can deplete daily budget on Micro tier when it fails and retries**. Add a 20-minute timeout watchdog.

## Hard rules

1. **No DuckDB.** Stack is Supabase Postgres (was SQLite locally, migrated 2026-05-19).
2. **Bronze is raw mirror.** Same column names as Redshift. Zero business logic.
3. **All business logic lives in `pipelines/silver/build.py`.** Never write SQL transforms in the dashboard.
4. **No emojis in code or dashboard.**
5. **Pesos colombianos:** European format (`$1.502.654,05` — dot thousands, comma decimal). "mil millones" NOT "billones".
6. **COP conversion: always Banrep TRM** from `dim_trm_diaria`. The Sixt internal TRM is NOT used.
7. **Convención `vw_*`:** all views materialized as `CREATE TABLE`. Pattern: `DROP TABLE IF EXISTS ... CASCADE; DROP VIEW IF EXISTS ... CASCADE;` before creating.
8. **Idempotence:** any pipeline runs twice without breaking anything.
9. **Dummy vehicle filter:** `vehiculo_int_num = 99999999` is a Sixt administrative placeholder. Filter it out from vehicle analytics with `TRIM(vehiculo) != ''`.
10. **No-show / cancelación filter:** contratos con `TRIM(placa) = ''` (asesor 7777777 sistémico) o `total_con_iva_usd = 0` son no-shows y cancelaciones. NO se cuentan como ingreso en Cierre Diario ni Cargos Granular. Filtro: `TRIM(COALESCE(placa,'')) <> '' AND COALESCE(total_con_iva_usd,0) > 0`.
11. **Standardized date range filter:** todas las páginas del dashboard usan `render_sidebar_filters()` de `components/filters.py`. NO crear datepickers propios en páginas nuevas — usar el sidebar unificado para consistencia.
12. **Operador de contrato (CRÍTICO):** en el datashare, `oprt_bed_checkout` es quien **entrega/apertura** el contrato (checkout = salida del vehículo) y `oprt_bed` es quien lo **recibe** en la devolución. Silver los tenía invertidos hasta 2026-08-26. La fuente sin ambigüedad es `fact_rental_vehicles.oprt_bed_handover` / `oprt_bed_return`; `oprt_bed_checkout` viene NULL ~18% del tiempo, así que la tabla de vehículos manda. Columnas silver: `operador_handover_codigo` (= apertura, la que comisiona) y `operador_devolucion_codigo`.
13. **Comisiones de asesor:** 5% sobre el cargo **con IVA** (= 5,95% del valor sin IVA), en COP a TRM Banrep del día de entrega, solo sobre la porción **counter** de cargos *pure counter* (prepagado = 0) y solo para códigos en `COMISIONABLES`. **OT y FI NO comisionan** (decisión de negocio 2026-08-26). Se atribuye a `operador_handover_codigo`, **salvo el UPGRADE (`UP`) hecho después de abrir** (2026-11-21): ese va a quien ENTREGÓ el carro de mayor categoría (tramo `rvnc_hser>0` de `fact_rental_vehicles` cuya letra de tamaño ACRISS sube vs el tramo anterior; un reemplazo a la misma categoría no mueve nada). `fact_comision_dia.operador_comision_codigo` = a quién se le paga (lo lee Cargos Granular), `regla_operador` = APERTURA | UPGRADE. **El datashare NO trae quién carga cada cargo** (la tabla de cargos no tiene operador ni log de cambios, revisado en todo el catálogo de Redshift): un adicional que no sea upgrade cargado por otro asesor a mitad de renta no se puede detectar. Caso origen: 9524830927 (abre 7798873, upgrade SFAR→RFAR lo entrega 7798630); en 2026 mueve 3 contratos. **PRORRATEO POR DÍA (desde 2026-08-27):** la base comisionable se reparte por día efectivo 24h del contrato en la tabla `silver.fact_comision_dia` (1 fila/contrato×día, `base_comision_cop_civa_dia`). Una renta que cruza meses aporta a cada mes SOLO sus días (N = `CEIL((devolución−entrega − 1h)/24h)`, mín 1, sobre la duración COMPLETA — real si cerró, programada si abierta; días = entrega+0..N−1). **El día es un bloque de 24h CON 1 HORA DE GRACIA (desde 2026-09-01):** el sistema no cobra día extra si se devuelve dentro de la hora siguiente al bloque, así que 25h = 1 día. Aplica a las 3 tablas con regla de 24h (`fact_comision_dia`, `gold_carro_dia`, `gold_cargo_dia`). Cargos Granular filtra por ventana `[desde,hasta]` sobre `fecha`, así que un asesor sede (ventana desde 1-ago) ve solo su porción de agosto en adelante. Impacto vs el método por-entrega: `docs/private/comparativa_comisiones_prorrateo.md`. Construida por `build_comision_dia` en `build.py`; regenerar comparativa con `python scripts/build_comision_dia.py`.
14. **Periodos de contrato (`chra_mser`):** un contrato modificado/extendido republica sus cargos en periodos nuevos (`mser` 0, 1, 2…; siempre arranca en 0). **NO son duplicados** — la suma de todos los periodos es el total que reporta Sixt en `rntl_revenue_rental`. Cuentan completos como ingreso, pero **solo el periodo 0 comisiona**: la extensión arrastra el adicional automáticamente y el asesor no lo vuelve a vender. Expuesto como `cargo_periodo` en `vw_rentals_detail`. 34 contratos históricos son multi-periodo, 7 en 2026.
15. **operational.op_asesores:** tabla maestra manual de asesores (nombre + codigo_silver + codigo_hr). Se mantiene con INSERT/UPDATE manuales. El pipeline NO la toca. Requerida para mostrar nombres en Cargos Granular via LEFT JOIN por `codigo_silver = operador_handover_codigo`.
16. **Grano del vehiculo = SEGMENTO, no contrato (CRITICO, 2026-08-30):** un contrato puede cambiar de carro a mitad de renta. La verdad por vehiculo esta en `bronze.rent_shop_ra_fct_rental_vehicles_franchise` a grano `(rntl_mvnr, vhcl_int_num, rvnc_hser)` — 1 fila por tramo, con placa/fechas/odometro reales. El header (`ra_fct_rentals_vwt`) solo trae el PRIMER carro (`vhcl_int_num`) y el ultimo (`vhcl_int_num_current`). **La PK del upsert incluye `rvnc_hser`** (fix 2026-08-30, misma familia del bug de charges; sin el, una placa reasignada dos veces en un contrato pierde tramos). `gold_carro_dia` usa el timeline por segmento (v4). **Ante un hueco de ocupacion de un carro, consultar `ra_fct_rental_vehicles` por `vhcl_int_num`, NUNCA `ra_fct_rentals_vwt`** (es el punto ciego). La equivalencia Redshift=bronze=silver solo vale al grano contrato. **Pendiente:** `vw_rentals_full/resumen/detail` siguen usando la placa del header (1 fila/contrato); conviene agregar `placa_inicial`/`placa_final` o lista de placas. Ver `reference_datashare_completitud`.

## Sixt data model — key columns

- `mndt_code = 409` → mandant Colombia. Always filtered.
- `rntl_mvnr` → contract number (PK of `fact_rentals`).
- `rsrv_resn` → reservation number (PK of `fact_reservations`). `rsrv_resn = 0` → walk-in (no online reservation).
- `chra_inty` → charge type: `'M'` = main (tercero/prepaid bucket), `'S'` = secondary (counter bucket).
- `chra_konr` → charge correction version. See "Konr rule" above.
- `rntl_agency1_type` → `'Wholesaler'` for OTA-booked rentals.
- `rsrv_prepaid_flg` → only `1` when Sixt central charged the client directly (sixt.com.co). Wholesaler prepayments show as `0`.
- `canal_cobro_tarifa` → derived: `SIXT_PREPAGO` / `WHOLESALER` / `COUNTER`. Covers both prepay scenarios.
- ACRISS → 4-letter category code. Decoded in `dim_vehicle_groups_decoded`.
- `oprt_bed` / `oprt_bed_checkout` → **ojo con los nombres**: `checkout` = entrega (apertura), `oprt_bed` = devolución. Ver hard rule 12.
- Bug: column is `rntl_distount_local` (typo in datashare, NOT `discount`).

## Dashboard pages

| Page | File | Access | Description |
|---|---|---|---|
| Landing | `app.py` | all | Summary KPIs (rentals, revenue, ticket, mix adicionales) |
| Cierre Diario | `1_Cierre_Diario.py` | all | Q2 resumen (1 row/contract) + Q1 detalle (per-charge factura with prepago/counter split, MIXTO labels, header table with Canal/Tercero) |
| Ingresos | `2_Ingresos.py` | admin | Tarifa vs adicionales by sede. RPD KPI. COP via Banrep per-row recalc. |
| Vehiculos | `4_Vehiculos.py` | admin | **Por categoría desde gold** (2026-10-31): ticket promedio por día rentado (= RPD), ocupación, RevPAU, flota prom y revenue por categoría, leyendo `gold_carro_dia` (24h+gracia, carro real de cada tramo, sin no-shows) con las **categorías del presupuesto** (`P._GC` + `ACRISS_CANON`: correcciones por placa, SDAH→EDAH, CDMR→EDMR). Antes era AVG del neto por contrato desde `vw_rentals_resumen` (valor completo al día de entrega, primer carro, con no-shows: CDMR ago-oct-2026 eran 35 no-shows). Upgrades/downgrades y top modelos siguen por contrato, ya sin no-shows. Rango que toca días recientes sale inflado (contratos abiertos repartidos solo sobre días transcurridos, igual que Analítica). |
| Disponibilidad | `5_Disponibilidad.py` | admin | Fleet snapshot (on-rent / ready-to-rent by sede and category) |
| Cargos Granular | `8_Cargos_Granular.py` | all* | Cargos estilo COBRA + tabla de comisiones por asesor. Admin: histórico completo y todas las sedes. Rol `sede`: solo su sede y **solo desde 2026-08-01** (`FECHA_MINIMA_SEDE`), porque antes de esa fecha la atribución de asesor estaba mal. |
| Facturas | `6_Facturas.py` | all | Invoice capture form (writes to `operational.invoices` + child `operational.invoice_approvals`). Fields: sede (locked for sede users), fecha, contrato, numero factura DIAN, **numeros de aprobacion (1..N, una fila por numero — desde 25-ago-2026 reemplazan el antiguo numero_recibo)**, monto counter + prepagado (IVA 19% extracted by backend). El historial tiene 2 vistas: normal (aprobaciones agregadas por coma) y "por numero de aprobacion" (una fila por numero, para join de contabilidad). Sede-role users have their branch locked. |
| Disponibilidad Flota | `7_Disponibilidad_Flota.py` | all | Monthly vehicle availability grid (vehicle x day). Combines auto data (rentals/reservations from Sixt) with manual entries (taller, PYP, transito, etc.). Staff can register/delete manual states. Writes to `operational.op_disponibilidad_manual`. |
| Analitica | `9_Analitica.py` | admin | **Capa gold, solo admin.** Métricas ácidas del período (todo prorrateado por día 24h según el rango): ocupación por ciudad, revenue, RPD, RevPAU, desglose de cargos por código/bucket, **todo vs mismo período del año anterior (YoY)**. Lee `gold_carro_dia` + `gold_cargo_dia`. USD/COP con el toggle del sidebar (COP a TRM del día de entrega). | **Ya vendido para los días que vienen** (2026-11-21, al final): tarifa T de los días futuros de rentas abiertas (`gold_tarifa_dia`, fecha ≥ hoy) por sede, resto del mes y meses siguientes; el período del sidebar no puede llegar al futuro.
| Presupuesto | `10_Presupuesto.py` | **solo trust_admin** | Presupuesto de ventas del próximo mes, **solo tarifa (cargo T)** — rentas de carro sin adicionales/coberturas/tax. Modelo bottom-up por (sede × categoría ACRISS): `flota × días × ocupación_esperada × RPD_tarifa`. Ocupación base = run-rate 3 meses × factor estacional (mes objetivo vs año anterior). **El RPD también lleva su propio factor estacional** (desde 2026-10-02, misma fórmula: RPD del mes del año anterior ÷ RPD de la misma ventana del año anterior, tope 0,5–1,5, **siempre calculado en USD** para no mezclar la TRM): antes solo se ajustaba la ocupación y la tarifa de temporada baja quedaba sobreestimada. Sep-2026: factor RPD 0,894; presupuesto 114.194 → 102.102 USD, cumplimiento real 93,5% → 104,5%. Usar `P.cell_rpd()` (no `rate_lookup()[1]`) para presupuestar. **Placas excluidas** (2026-10-02, `operational.presupuesto_exclusion_placa`: placa PK, `desde_mes`, motivo, created_by): para todo mes ≥ `desde_mes` el presupuesto las trata como si NO EXISTIERAN — salen de la flota, de la ventana de tasas, del factor estacional y de los carro-días de traslados (filtro `NOT (placa = ANY(:ex))` en `components/presupuesto.py`). Es lo mismo que hace gold cuando Sixt da de baja un carro, así que al salir no cambia nada más. El real no se toca. Se gestiona en la sección *Placas excluidas del presupuesto* de la página 10. Cargadas desde sep-2026: FIW764, FIW787, KZO842, KUO619 (SDAR) y FIW077, FIW574 (SFAR), por salir de la flota. Interactivo: editar ocupación esperada **por sede Y por categoría** (los factores se combinan multiplicativamente sobre la ocupación base) → recalcula en vivo (las columnas computadas se leen de `session_state["edited_rows"]` para que el presupuesto sea live). **Respeta el filtro de sedes del sidebar** (desde 2026-09-22): con UNA ciudad seleccionada, la tabla de categorías muestra y edita la ocupación de esa **(sede × ACRISS)** y se guarda con `dimension='sede_cat'`, clave `'GRUPO|ACRISS'`; un override por celda manda sobre el ajuste global de la categoría en cualquier alcance. Agrupa por CIUDAD: elegir cualquier sede de Medellín trae las dos. **Cada edición se guarda sola** (desde 2026-10-02, `on_change` del editor → `operational.presupuesto_ocupacion`, PK `(mes, dimension, clave)` con dimension ∈ {sede,cat,sede_cat}; solo se guardan las filas editadas). Antes había un botón Guardar y una edición sin guardar se perdía al cambiar de página, así que Presupuesto con traslados nunca la veía. Traslados muestra la misma ocupación esperada por ciudad / **Volver a lo pre-calculado** (con una sede en alcance borra solo lo de esa sede). Escenarios ±10%; comparación vs el mismo mes del año anterior con delta. **Ocupación en días** (2026-10-05, ambas páginas): columnas *Carro-días* (carros × días del mes), *Días rentados esperados* (carro-días × ocupación) y *Ocupación resultante (%)* (= días / carro-días). La *esperada* de la sede es un INPUT; si se editaron categorías de esa sede, la resultante es la que de verdad usa el presupuesto (sep-2026 Bogotá: esperada 59,6%, resultante 67,0% por las categorías guardadas). Traslados además muestra días esperados con traslados y, en meses cerrados, días rentados reales. **La FLOTA es una foto del padrón activo al último día de `gold_carro_dia`, NO un conteo de la ventana de 3 meses** (fix 2026-09-22): antes, un carro que entraba después del cierre de la ventana (p.ej. el 24-sep con ventana jun–ago) contaba 0 y la flota solo crecía con ~2 meses de retraso, mientras que las bajas sí eran inmediatas (el roster de gold es el activo actual, así que un defleeteado desaparece retroactivamente). Ocupación y RPD siguen saliendo de la ventana de 3 meses — son tasas; lo que multiplica es la flota de hoy. Sede de cada placa = la de su **último día libre** (`rented_day=0`), no la modal de 30 días: en gold la sede solo se mueve con un **traslado** (`Internal Products`), así que un traslado entre ciudades mueve la flota del presupuesto el mismo día (la modal tardaba ~15 días; validado con NPM554 Medellín→Bucaramanga el 20-sep). Los días rentados se ignoran (ruido de one-way). **ACRISS unificados solo en el presupuesto** (2026-10-02, `ACRISS_CANON`): SDAH→EDAH y CDMR→EDMR; SDMR queda aparte. **Listado auditable** de placas (expander + Excel) que sale del MISMO DataFrame que el conteo de flota. `gold_carro_dia` es único por `(placa, fecha)` — no hay doble conteo por segmentos. **Comparación año anterior** desde `gold_cargo_dia` código T, NO desde `gold_carro_dia.tar_`: este último solo trae placas del roster activo y pierde el ingreso de carros defleeteados (carro/cargo = 99,7% en 2026, 95% en 2025, 85% en sep-2024). El factor estacional todavía lee el año anterior desde `gold_carro_dia` (mismo sesgo, menor por ser cociente). Gate por `username == 'trust_admin'`. Lee `gold_carro_dia` (`tar_*`). **Selector con todos los meses del año en curso** (histórico) + los 2 siguientes, compartido con la página 11 (`session_state['presup_mes']`); para un mes pasado, ventana (3 meses cerrados anteriores al mes) y foto de flota se toman como al inicio de ese mes. **Foto de flota = PRIMER DÍA del mes** (desde 2026-10-05; antes el cierre del mes anterior: QKP640 amanecía el 1-sep en Bogotá pero al 31-ago figuraba en Bucaramanga, y Bogotá salía con 5 IDAH en vez de 6). **Categorías corregidas** (`operational.presupuesto_categoria_placa`: placa PK → acriss): solo presupuesto, aplicadas a toda la historia de la placa vía la subconsulta `_GC` de `components/presupuesto.py`; el listado muestra *ACRISS Sixt* y *Categoría*. Cargadas: NPM571, NGW352, NPQ347 → SDMR (notas de la dirección) y NPL386, NPN685, NPM363 → SDMR (Excel de disponibilidad de sep-2026); todas figuran EDMR en Sixt/COBRA. QQT746 (robado) excluida desde oct-2026; NPM363 (en Cartagena, sin rentas desde el 10-ago) excluida sep–oct-2026. **Exclusión con fin** (`hasta_mes`, 2026-10-30): la placa vuelve a la flota el mes siguiente pero sigue fuera de las tasas mientras la ventana de 3 meses toque el período excluido (`excluded_plates_rates`). **Ubicaciones corregidas** (`operational.presupuesto_ubicacion_placa`: placa PK → ciudad desde un mes): solo pisan la ciudad de la foto de flota y la proyección de traslados; la historia y las tasas siguen con gold. Cargada: NPN023 → Bogotá desde nov-2026. Cruce con `docs/disponibilidad septiembre.xlsx` (2026-10-05): 109/110 placas con misma ciudad y categoría; la única diferencia es NPM363, excluida. Muestra el real del mes del año presupuestado + cumplimiento si el mes ya cerró. Lógica compartida en `components/presupuesto.py`. |
| Cobro Anticipado | `12_Cobro_Anticipado.py` | **solo trust_admin** | Por contrato (rango del sidebar sobre fecha de **entrega** o de **devolución** — como COBRA —, y sedes; sin no-shows): cuánto es **anticipado** (a reclamar a Sixt / mayorista / agencia) y cuánto se cobró en **counter**, USD con IVA. KPIs, tabla "A quién reclamar" (Sixt prepago web vs cada mayorista/agencia), tabla de contratos con filtro (todos / con anticipado / solo counter / para revisar), Excel, detalle por contrato con sus cargos (cubo main/secondary) y columnas de prepago y voucher de la reserva. Lee `silver.fact_cobro_contrato`. |
| Documentos | `13_Documentos.py` | **solo trust_admin** (piloto) | **EL CONTRATO ES LA LLAVE (2026-11-11):** carpetas `Contratos/<CONTRATO>` (Storage `contratos/<CONTRATO>/<archivo>_<HHMMSS>_<4hex>.<ext>`), nombres `<CONTRATO>_<TIPO>_<AAAAMMDD>.<ext>` SIN placa: el contrato es único para siempre y la placa puede cambiar a mitad de renta. **El asesor NO digita la placa** (2026-11-11): `doc_contratos.placa` (nullable) guarda las placas del sistema al firmar si el contrato ya llegó (vista: `placas_al_firmar`); el panel y la validación muestran las placas vivas de todos los tramos. Ya no existe el estado "placa no coincide" ni *Corregir placa*. **Adjuntos sin firma** (se pueden cargar después, pero **la validación los exige** en todo expediente: estado *Falta comprobante o factura*): `COMPROBANTE_PAGO` (voucher escaneado) y `FACTURA_ELECTRONICA`, PDF/JPG/PNG, en Nuevo o después desde la carpeta del contrato (`E.agregar_adjuntos`, reemplaza el vigente del mismo tipo). Plan: leerlos con IA para quitar la digitación de Facturas. **La pestaña Contratos solo tiene "nuevo contrato firmado"** (contrato, trámite, cliente, idioma, contrato PDF + comprobante + factura; sin placa); los expedientes se ven en **Archivos generales → Contratos / <CONTRATO>** (panel con datos, faltantes, agregar adjuntos, versiones anteriores, eliminar). Migración de los 2 expedientes de placa→contrato con `E.migrar_a_contrato()` (idempotente, ya corrida). **4 pestañas** (2026-11-10): **Contratos** — **nuevo contrato firmado**: contrato + placa + **trámite** (`RENTA` = contrato + addendum + información de renta; `SOLO_CONTRATO` = solo el contrato: no toda firma lleva anexos), nombre del cliente e idioma (ES/EN) de la información de renta; el asesor sube SOLO el contrato; UNA firma se estampa en todos con vista previa lado a lado. **Plantillas** `operational.doc_plantillas` (tipo ADENDUM/INFO_GENERAL × idioma, versionadas, 1 activa por tipo×idioma) con **`campos` jsonb**: firma y textos (nombre / contrato / fecha) en posiciones exactas (% de la hoja, y desde abajo), editables desde la pestaña con vista previa; `D.estampar_campos` los pone en una pasada. Cargadas 2026-11-10 desde `docs/private/plantillas/` (gitignored: texto con copyright de PurCo): `addendum_en` (agreement number, Print Name, Signature, Date), `informacion_renta_es` / `_en` (FIRMA/SIGNATURE en pág. 2). TIPO en el nombre = CONTRATO | ADDENDUM | INFO_RENTA_ES/EN | CONTRATO_SIN_FIRMA | COMPROBANTE_PAGO | FACTURA_ELECTRONICA. `operational.doc_contratos` 1 fila/contrato: placa digitada, `tramite`, `requeridos`, `firmante_nombre` (el CLIENTE; el usuario del dashboard va en `creado_por`/`firmado_por`), `idioma`, `carpeta_id`, `firmado_at`. Re-firmar reemplaza (el viejo queda `eliminado` = versión anterior). Formato placa `^[A-Z]{3}[0-9]{3}$`, contrato 10 dígitos. **Validación** (como Facturas, filtro lateral): Al día / Pendiente (aún no llega del sistema) / Faltan documentos firmados (según `requeridos`) / Falta comprobante o factura (`ADJUNTOS_REQUERIDOS`) / Sin documentos (contratos de silver entregados desde `expedientes.FECHA_INICIO` sin expediente). **Archivos generales** = carpetas libres. **Bug corregido (E2E con navegador real):** el trigger de `st.components.v2` vuelve a `None` en CUALQUIER rerun, y el panel lo tomaba como "Limpiar" → la firma se borraba al presionar Guardar y no se guardaba nada; ahora *Limpiar* manda `{limpiar: true}` explícito. **Producción (2026-11-10):** el guardado es ATÓMICO (sube los PDF y luego registra todo en UNA transacción con `pg_advisory_xact_lock(contrato)`; si falla borra lo subido) — probado con 7 guardados simultáneos (3 sobre el mismo contrato): siempre 1 vigente por (contrato, tipo), 0 huérfanos en Storage. Vista **`operational.vw_documentos_contratos`** (VIEW real, 1 fila/documento, con `link_carpeta` al panel de Supabase Storage) para consultar desde el SQL Editor. Prueba real 2026-11-10: contrato 9525194370 / QQT750 (contrato de mentira, cliente "CLIENTE DE PRUEBA") → Al día. **HOJAS DE CÁLCULO (2026-11-19, `components/hojas.py` + `components/hoja_calculo/`):** requisito para apagar Odoo (reunión con la dirección 17-nov): las usuarias crean Excel, columnas, pestañas y fórmulas SIN pedirle nada al desarrollador. Motor **o-spreadsheet** (el mismo de las hojas de Odoo, LGPL, desde jsdelivr `@odoo/o-spreadsheet@19.0.57` + owl 2.8.2) en un componente `declare_component` con el protocolo de Streamlit hecho a mano (`index.html`); UI en español (`es.json` sacado de los `.po` de Odoo) y locale es_CO (`.` miles, `,` decimal, `;` entre argumentos; las funciones siguen en inglés: SUM, VLOOKUP, como en Odoo). En *Archivos generales*: *Nueva hoja de cálculo*, y sobre un .xlsx el botón *Abrir y editar en la app* (se convierte en el navegador; el .xlsx original pasa al historial al primer guardado). Contenido VIVO en `operational.hojas.data` (jsonb, la base SÍ tiene PITR, Storage no; el documento tiene `storage_path` virtual `hoja:<uuid>` y mime `application/vnd.trust.hoja+json`). **Se guarda sola**: cada comando *core* (`o_spreadsheet.coreTypes`) + UNDO/REDO programa un guardado 1,5 s después (OJO: `new-local-state-update` solo existe en modo colaborativo). **Una persona edita a la vez** (`editor`/`editor_hasta`, vence a los 10 min sin cambios, cada guardado lo renueva); los demás la ven en solo lectura con aviso y botón *Actualizar*. Al empezar cada sesión de edición se guarda una foto en `operational.hojas_versiones` (*Versiones anteriores* → volver). *Archivo → Descargar como Excel (.xlsx)* desde el menú del motor. El editor va en un `@st.fragment`: el autoguardado no re-ejecuta toda la página. Los args del componente NO deben cambiar mientras está abierto (solo monta en el primer render; para recargar se cambia la key con un nonce). Probado E2E con `FOTOMULTAS 2026.xlsx` real de Odoo (11 pestañas, celdas combinadas, formato): conversión, teclado, autoguardado, descarga, bloqueo, hoja nueva. Limitación: no lee xlsx con `inlineStr` (los de openpyxl/pandas); los de Excel y Odoo usan sharedStrings. **Gotcha de Streamlit (arreglado aquí):** un `st.rerun()` que corta el script ANTES de dibujar un widget con key borra su estado (el selector de carpeta volvía a la primera); re-aplicar con `doc_carpeta_pendiente`. `docs/odoo/` (ejemplos y dumps de Odoo) está en `.gitignore`. Lógica en `components/expedientes.py`. Reemplazo de Odoo Documents sobre **Supabase Storage** (bucket privado `documentos`). Carpetas en árbol (`operational.doc_carpetas`, `odoo_folder_id UNIQUE` para la migración), índice de archivos `operational.documentos` (`storage_path`, sha256, `odoo_attachment_id UNIQUE` = idempotencia al cargar dumps de Odoo, borrado lógico). Subir / abrir (URL **firmada de 5 min**, la llave nunca llega al navegador; vista previa de PDF, imagen y texto) / descargar. **Firma con mouse**: componente `st.components.v2` (canvas) que devuelve los TRAZOS y `pypdf` los dibuja como vector sobre la página (transparente, respeta `/Rotate`); antes de guardar se ve la **vista previa de la página firmada** (pypdfium2 rasteriza: el visor de PDF del navegador no carga dentro de Streamlit) y se guarda una COPIA (`firmado_de` → original) en la carpeta raíz **Documentos firmados** (se crea sola). La leyenda del PDF solo dice *"Firmado el <fecha>"*; **quién** firmó queda en `firmado_por`/`firmado_at`. **Atado a contrato → placa(s)** (2026-11-09): `contrato` + `placas text[]` (foto de TODAS las placas del contrato: header + cada tramo de `fact_rental_vehicles`×`dim_vehicles`, hard rule 16) + `sede_nombre`; buscador por contrato o placa en todas las carpetas. Las lecturas de esta página NO usan el `load_query` cacheado de common (5 min). Auth propia ⇒ todo pasa por el backend con `SUPABASE_SERVICE_ROLE_KEY` + `SUPABASE_URL` (secrets), REST con `requests` (`components/storage.py`), sin supabase-py; el permiso por sede se aplicará en código. **Los backups/PITR de Supabase NO cubren Storage.** Lógica en `components/documentos.py`. |
| Metas de la sede | `14_Metas_Sede.py` | **todos** (sin tocar secrets: `auth.PAGINAS_PARA_TODOS`) | Para los asesores (2026-11-21). Solo lectura. **El presupuesto del mes está CONGELADO** (2026-11-21, `operational.presupuesto_foto`: 1 fila/mes, `data` jsonb con celdas ciudad×categoría (`n`, `occ_base`, `rpd_usd`, `rpd_cop`), las PLACAS de la foto (listado), las tasas USD y COP (`rates`: celda, categoría, globales, `f_occ`, `f_rpd`), `factor` y `snap`; `P.base_mes`/`P.foto`). El modelo se recalcula cada noche y se MOVÍA solo (Sixt da de baja un carro → gold borra su historia, también el día 1; correcciones en la ventana de 3 meses): nov-2026 arrancó en 126.465,26 USD y al 21-nov daba 123.947,91 sin ediciones. Con foto, **10_Presupuesto, 11_Presupuesto_Traslados y 14_Metas_Sede leen TODO de la foto**; solo la ocupación esperada (escenario guardado) sigue editable y mueve las tres. Traslados sigue a las MISMAS placas de la foto día a día con la ciudad real de gold (para comparar contra la foto): una placa que Sixt dio de baja sigue en su última ciudad conocida (`sin dato (foto)`), una que entró después de la foto NO cuenta (se lista en el caption), los días futuros se proyectan donde quedó cada placa. Exclusiones/recategorizaciones/ubicaciones cargadas después de congelar no afectan ese mes (hay que reemplazar la foto). La foto se toma sola la PRIMERA vez que alguien abre Metas en el mes en curso, o a mano en 10_Presupuesto (expander: foto vs datos de hoy + *Reemplazar la foto con los datos de hoy*). Mes pasado sin foto = en vivo. Nov-2026: foto del 21-nov con el RPD de cada ciudad (celdas y tasas) escalado para dar exactamente los valores del inicio de mes que pasó la dirección (`congelar(..., ajuste_ciudad_usd)`). El valor congelado = presupuesto de tarifa T de la CIUDAD con el escenario guardado (`P.presupuesto_ciudad`, igual al total de 10_Presupuesto sin filtro), repartida por días en **semanas lunes-domingo** (`P.semanas_mes`: un pedazo de <4 días al inicio/fin del mes se une a la semana vecina). Real = `gold_tarifa_dia` hasta AYER (corte; el pipeline carga de madrugada); los días siguientes de rentas abiertas = *Ya vendido*. KPIs: meta, vendido, cumplimiento a la fecha (vs meta pro-rata de días corridos) y **Asegurado del mes = vendido + ya vendido** (días futuros de rentas abiertas, 2026-11-21) con aviso del **hueco por llenar** (total y por día que queda); la tabla semanal trae *Asegurado*, *Cubierto (%)* (vs la meta de la semana completa, también en semanas por venir) y *Falta*; tabla semanal (Cumplida / No cumplida / En curso / Por venir), detalle diario y vendido por sede (Medellín = 2 sedes, una meta). Usuario de sede: fijo en su ciudad por el filtro del sidebar; admin elige ciudad o todas. El rango de fechas del sidebar no aplica. Meses: los del año en curso hasta el actual. |
| Presupuesto con traslados | `11_Presupuesto_Traslados.py` | **solo trust_admin** | Mismas tasas y escenario guardado que Presupuesto, pero la flota en **carro-días reales por ciudad**: días pasados = ciudad de `gold_carro_dia` día por día (misma atribución que la ocupación: un día rentado cuenta para la sede que entregó el carro); días futuros = ubicación actual. Un carro que pasa de Medellín a Pereira el día 5 deja los días 1-4 en Medellín y del 5 en adelante en Pereira. Mes futuro = idéntico a Presupuesto. **Escenarios** (Conservador −10% / Base / Optimista +10%, definidos UNA vez en `P.ESCENARIOS` y usados por las dos páginas; desde 2026-10-05): fila de KPIs sobre los carro-días con traslados, con el valor de la foto debajo (= el de Presupuesto) y, en meses cerrados, el % del real contra cada escenario; tabla de escenarios por ciudad. Gráfico de carros por ciudad día a día, lista de movimientos (traslado vs entregado en renta en otra ciudad), detalle ciudad × categoría y real vs presupuesto con traslados. **Mes en curso CON % de cumplimiento desde 2026-11-21** (antes se ocultaba porque gold repartía los contratos abiertos solo sobre los días transcurridos e inflaba el real: 272% en Bogotá el 2-oct con 1 día; resuelto en silver con la duración completa). |

## Disponibilidad Flota (operational.op_disponibilidad_manual)

### Color convention (manager-defined)
- **Green** (#c8e6c9): Rentado — vehicle generating revenue (good)
- **Blue** (#bbdefb): Reservado — future reservation
- **Red** (#ffcdd2): Taller — in maintenance (bad, out of service)
- **Light green** (#e8f5e9): Disponible — ready to rent
- **Yellow** (#fff9c4): PYP — pico y placa restriction
- **Gray** (#e0e0e0): Transito — between branches
- **Cyan** (#b2ebf2): Lavado — being washed
- **Dark** (#424242): Bloqueado — docs/fines/legal

### ACRISS display order
Fixed order matching real operations: EDMR, SDMR, CDMR, IDAH, SDAR, CFAR, IFAR, SFAR, RFAR. Note: SDMR and CDMR are the same category (CDMR is used in Pereira).

### Per-sede exceptions
- **Pereira** (`PEREIRA AIRPORT MATECANA INTL`): IDAR and SDAR are filtered out from both the grid and the vehicle selector.

### Schema (operational.op_disponibilidad_manual)
Key columns: `id` (PK), `vhcl_int_num`, `placa`, `fecha` (date), `estado`, `nota`, `asesor_codigo`, `sede_codigo`, `created_by`, `created_at`. Unique constraint on `(vhcl_int_num, fecha)` — UPSERT on conflict.

### Silver view: vw_disponibilidad_vehiculo_dia
Materialized by `build_disponibilidad_vehiculo_dia()`. 1 row per (vehicle x day), covering current month +/- 1 month. Priority: manual > rental > reservation > default (disponible). Reservations join loosely by ACRISS + sede (not specific vehicle) since open reservations don't have a vehicle assigned.

## Facturas workflow (operational.invoices)

Facturas have a lifecycle: **abierta (draft) → finalizada (cerrada)**. Each factura belongs to a sede and is only visible/editable by users of that sede (admin sees all).

### Create → Edit → Finalize → Validate flow

1. **Asesor creates factura** (draft): types contrato, monto counter + prepagado, numero factura DIAN y uno o varios **numeros de aprobacion** (una fila por numero en un `data_editor`; se guardan en la tabla hija `operational.invoice_approvals`). Backend computes `monto_total = counter + prepagado`, `monto_base = total / 1.19`, `iva = total - base`, `prepaid = prepagado > 0`. Status: `finalizada = FALSE`.

2. **Asesor edits** (while rental is open): clicks "Editar" on an open factura → form pre-fills (montos + aprobaciones existentes) → edits montos/aprobaciones → "Guardar cambios" (UPDATE + replace de las aprobaciones: delete+insert en la tabla hija). Can edit as many times as needed.

3. **Vehicle returned → asesor finalizes**: clicks "Finalizar" → sets `finalizada = TRUE`, `finalizada_at = NOW()`, `finalizada_por = username`. **Guard (31-ago-2026):** si `monto_counter != 0` (se cobró algo en counter), la factura DEBE tener `numero_factura` (DIAN) **y** ≥1 `numero_aprobacion` para poder finalizar; si falta alguno, el botón muestra error y no cierra. Aviso proactivo en la sub-línea de cada abierta ("Falta num factura / aprobacion") + contador en el resumen.

4. **Validation runs automatically**: for every finalized factura, the page compares `monto_total` (what asesor typed) vs `total_con_iva_usd * TRM_Banrep(handover_date)` (what silver computed from Sixt charges). Tolerance: $500 COP for rounding.
   - **Green**: amounts match within tolerance → all good.
   - **Red alarm**: difference > $500 COP → shows discrepancy + "Reabrir" button.
   - **Yellow (pendiente)**: contract not yet in silver (pipeline hasn't pulled it from Redshift yet) → no false alarm, just informational. Validation kicks in automatically after the next pipeline refresh.

5. **Reabrir**: if mismatch detected, asesor clicks "Reabrir" → reverts to draft (`finalizada = FALSE`) → asesor edits → re-finalizes → validation re-runs.

### Per-sede isolation

All factura queries filter by `sede_nombre = :user_sede` for sede-role users. A sede user **cannot** see, edit, finalize, or reopen another sede's facturas. The filtering is at the SQL level, not just UI-level.

### Schema (operational.invoices)

Key columns: `invoice_id` (PK), `rntl_mvnr` (contract), `sede_nombre`, `fecha_emision`, `numero_factura` (DIAN), `numero_recibo` (**DEPRECATED desde 25-ago-2026** — ya no se escribe; los numeros ahora viven en la tabla hija), `monto_total` (counter + prepagado, IVA included), `monto_counter`, `monto_prepagado` (COP), `monto_prepagado_usd` (**desde 25-ago-2026** — valor REAL prepagado en USD que digita el asesor desde COBRA; opcional pero **obligatorio si monto_prepagado COP > 0**, el form bloquea el guardado si falta; se captura en USD para no depender de la TRM), `monto_base` (backend-computed: total/1.19), `iva` (backend-computed), `prepaid` (boolean: prepagado > 0), `finalizada` (boolean), `finalizada_at`, `finalizada_por`, `revisada` (boolean) + `revisada_at`/`revisada_por`, `observacion_diferencia` (**desde 31-ago-2026** — texto libre que explica por que hubo un descuadre legitimo; se edita inline en el historial y **SOLO el perfil `trust_admin`** (username, no cualquier admin) puede escribirla; audit en `observacion_diferencia_at`/`observacion_diferencia_por`), `capturado_por`, `capturado_at`. Las columnas de revision/observacion se crean self-healing via `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` en un `@st.cache_resource` al cargar la pagina.

### Pagos en counter (operational.invoice_payments) — desde 18-dic-2026

Tabla hija: `payment_id` (PK), `invoice_id` (FK → invoices, ON DELETE CASCADE), `forma_pago` (`Efectivo` / `Voucher` / `Cobro no presencial` / `Transferencia`, `common.FORMAS_PAGO`; NULL solo en los pagos migrados), `monto_cop` (con IVA), `created_at`. **Una fila por pago**: el campo único "Monto en counter" pasó a ser un `data_editor` dinámico como el de aprobaciones. **Los pagos en counter van SOLO en pesos** (pedido de contabilidad, 18-dic): `monto_usd` e `invoices.monto_counter_usd` existen pero quedan en NULL. `invoices.monto_counter` = SUM(`monto_cop`), recalculado al guardar (`replace_invoice_payments`, delete+insert), así que historial, validación contra silver y regla de finalizar siguen leyendo el total; el historial muestra solo el total. Validación: fila con valor sin forma de pago, o forma sin valor → error y no se guarda. La forma de pago es un dropdown (`SelectboxColumn`), la página la revalida contra `FORMAS_PAGO` y la base la restringe con `chk_invoice_payments_forma`. **No usar `required=True` en la columna de forma de pago:** Streamlit descarta en silencio una fila nueva con una celda requerida vacía y la factura se guardaba sin ese pago (encontrado en el E2E). Columnas de valor con `step=0.01` (con `step=1` el NumberColumn solo acepta ENTEROS). Migración: 1.920 facturas con `monto_counter > 0` → 1 pago sin forma de pago cada una (suma idéntica, 2.682.887.063,97 COP); al editar una de esas hay que elegir la forma de pago (decisión de la manager: las 56 abiertas la completan al editarlas; Finalizar no la pide). La tabla se crea sola (`_ensure_pagos_table`).

**Prepagado SOLO en USD** (18-dic-2026, pedido de contabilidad): el form ya no tiene la casilla de prepagado en COP. El asesor escribe `monto_prepagado_usd` (el valor de COBRA) y el sistema calcula `monto_prepagado` (COP) = USD × TRM Banrep del **día de entrega** del contrato (la misma que usa la validación contra silver, así que el prepagado no genera diferencia), o de la fecha de emisión si el contrato todavía no está en silver; se informa la conversión al guardar. Facturas viejas con prepagado solo en COP (1 abierta, 405 cerradas): al editarlas, si el USD queda en 0 se conserva el COP anterior. Probado E2E: 100,50 USD → 347.673 COP a TRM 3.459,43.

### Numeros de aprobacion (operational.invoice_approvals) — desde 25-ago-2026

Tabla hija: `approval_id` (PK), `invoice_id` (FK → invoices, ON DELETE CASCADE), `numero_aprobacion` (TEXT, alfanumerico ej. 04053Z/100000/09072I), `created_at`. **Una fila por numero** → una factura tiene 1..N aprobaciones. Reemplaza el antiguo `numero_recibo` (single). El form usa un `data_editor` (una fila por numero) con split defensivo (rompe cualquier `XXX/XXX` pegado). Migracion inicial: los `numero_recibo` viejos se partieron en filas (143 facturas traian varios juntos). Helpers en `common.py`: `execute_write_returning` (INSERT ... RETURNING) y `replace_invoice_approvals` (delete+insert).

## COBRA report reconciliation (manager's monthly batchfile)

COBRA produces a monthly Excel with 4 buckets per sede. Silver's per-charge totals reconcile to COBRA within ~0.1% when bucketed correctly.

### Bucket mapping (silver `cargo_codigo` → COBRA column)

| COBRA column | Silver codes | Notes |
|---|---|---|
| **VENTAS** | `T` | Tarifa core |
| **COBERTURAS** | `BF` + `LD` + `SL` | Full cover + LDW + liability |
| **ADICIONALES** | everything else except `Y` (`OT`, `OW`, `DC`, `FI`, `AD`, `AE`, `CL`, `OH`, `CS`, `RL`, `DL`, `BC`, `PP`, `BS`, `VA`, `RU`, etc.) | All other counter charges |
| **TAX** | `Y` (location/airport surcharge) | **NOT Colombian IVA**. Despite the column name, this is the airport concession fee. Real IVA is computed separately. |

### Contract-set difference (by design, not a bug)

COBRA and silver use different date fields for "month X" filtering:

- **COBRA**: contracts CLOSED/RETURNED in month X, with long-term leases pro-rated monthly (~1/12 of annual value per month).
- **Silver `vw_rentals_resumen`**: contracts where `fecha_handover_real::date BETWEEN ...`, with each rental's FULL value attributed to its handover month.

Validated March 2026: 288 contracts overlap (~80%), 71 silver-only (March handover → April return), 68 COBRA-only (handed over earlier, returned/billed in March). Silver $119,137.64 vs COBRA $119,271 = **99.89% agreement**.

### Konr rule (validated, do not weaken)

Sixt does **full restatement** on konr corrections: every konr+1 wave republishes ALL valid positions. The silver rule (`MAX(konr) per (mvnr, inty, pos) == MAX(konr) global per mvnr`) is correct and loses zero revenue. Verified March 2026: 0 rows flagged as "dropped — partial-restatement candidate", $0 dropped.

Unica excepcion conocida: contratos multi-periodo donde `konr` y `mser` se cruzan (3 contratos, 2022-2024). Documentada y aceptada — ver "Limitacion conocida y aceptada: konr x mser".

## Useful commands for one-off debugging

```python
# Run a single silver builder function
python -c "from pipelines.silver.build import build_rentals_resumen; from pipelines._common import get_engine; build_rentals_resumen(get_engine('silver,bronze'))"

# Check silver column exists
# In Supabase SQL Editor:
SELECT column_name FROM information_schema.columns WHERE table_schema='silver' AND table_name='vw_rentals_resumen' AND column_name = 'prepagado_usd';

# Validate a specific contract
SELECT numero_contrato, prepagado_usd, counter_usd, ROUND((prepagado_usd + counter_usd) * 1.19, 2) AS total_con_iva FROM silver.vw_rentals_resumen WHERE numero_contrato = 9523011485;
```

## Reference docs

- [ARCHITECTURE.md](ARCHITECTURE.md) — design decisions, end-to-end flow
- [docs/source_of_truth.md](docs/source_of_truth.md) — queries for dashboard v2
- [docs/coding_style.md](docs/coding_style.md) — how to write a new silver view
- [docs/charge_codes.md](docs/charge_codes.md) — dictionary of T, BF, SL, etc.
- [docs/runbooks.md](docs/runbooks.md) — SSH/Redshift troubleshooting
