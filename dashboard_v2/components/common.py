"""Helpers compartidos del dashboard v2 (target: Supabase Postgres).

Diferencias frente al v1:
  - Conexion read-only a Supabase Postgres via SQLAlchemy. search_path =
    silver, operational (asi vw_*/dim_* resuelven sin prefijo y los inserts
    de invoices pueden referenciar operational.invoices).
  - Formatos COP estilo europeo: $1.502.654,05 (punto miles, coma decimales).
  - Helper apply_trm() para multiplicar USD x TRM Banrep en COP cuando el
    toggle del usuario lo pide. La unica conversion TRM permitida.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, event, text

# Resolver root del proyecto para importar scripts/get_secret.py
_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from scripts.get_secret import get_secret  # noqa: E402

ASSETS_DIR = Path(__file__).parent.parent / "assets"

SIXT_ORANGE = "#ff6900"
SIXT_ORANGE_DARK = "#e55a00"
SIXT_BLACK = "#000000"

PLOTLY_LAYOUT = dict(
    font=dict(family="Helvetica Neue, Arial", size=12, color="#333333"),
    plot_bgcolor="white",
    paper_bgcolor="white",
    colorway=[SIXT_ORANGE, "#000000", "#666666", "#999999", "#cccccc", "#ffaa66"],
    margin=dict(l=20, r=20, t=40, b=20),
)


@st.cache_resource
def get_engine():
    """SQLAlchemy engine cacheado, apuntando a Supabase Postgres.

    search_path: silver primero (analytics), operational despues (invoices form).
    El pooler de Supabase ignora `-c options` en algunos casos; un event
    listener lo aplica via SET inmediatamente despues de cada connect, lo cual
    es 100% confiable.
    """
    url = get_secret("SUPABASE_DB_URL")
    # Forzar psycopg2 (el unico driver en requirements.txt). SQLAlchemy 2.1
    # cambio el default de 'postgresql://' a psycopg3, y sin esto la app revienta
    # con ModuleNotFoundError: No module named 'psycopg'. Mismo fix que
    # pipelines/_common.py::_ensure_pg().
    for pref in ("postgresql+psycopg://", "postgresql+psycopg3://",
                 "postgresql://", "postgres://"):
        if url.startswith(pref):
            url = "postgresql+psycopg2://" + url[len(pref):]
            break
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=300,
    )

    @event.listens_for(engine, "connect")
    def _set_session_state(dbapi_conn, _conn_record):
        with dbapi_conn.cursor() as cur:
            cur.execute("SET search_path TO silver, operational, public")
            cur.execute("SET statement_timeout = '60s'")

    return engine


# user-scoped caching: incluimos el usuario autenticado en la cache key para
# que los resultados queden aislados por sesion. Util si en el futuro se
# multiusuario (hoy es single-user pero la firma ya esta lista).
def _current_user() -> str:
    return st.session_state.get("dashboard_user", "anon")


@st.cache_data(ttl=300)
def load_query(sql: str, params: tuple | dict = (),
               _cache_user: str = "") -> pd.DataFrame:
    """
    Ejecuta sql + params contra Supabase y devuelve DataFrame.
    Params pueden ser tupla (positional, traducimos ? -> %s) o dict (nombrados con :name).
    _cache_user (prefijo _ para no participar del hash) es opcional; lo seteamos
    desde el wrapper si queremos cache por usuario.
    """
    engine = get_engine()
    # Soporte para queries legacy con placeholders '?': traducimos a numerados
    # de Postgres ($1, $2...) via sqlalchemy text() con :p0, :p1, ...
    if isinstance(params, (tuple, list)) and "?" in sql:
        # convertir cada ? en :p0, :p1, ...
        named = {}
        out_sql = []
        i = 0
        for ch in sql:
            if ch == "?":
                out_sql.append(f":p{i}")
                named[f"p{i}"] = params[i]
                i += 1
            else:
                out_sql.append(ch)
        sql = "".join(out_sql)
        params = named
    params = _clean_params(params)
    with engine.connect() as conn:
        # Set search_path explicitly en ESTA conexion antes de la query.
        # El pooler de Supabase no honora el event-listener ni connect_args
        # consistentemente, asi que lo seteamos inline. Cheapo (~1ms).
        conn.execute(text("SET search_path TO silver, operational, public"))
        if isinstance(params, dict):
            return pd.read_sql_query(text(sql), conn, params=params)
        if not params:
            return pd.read_sql_query(text(sql), conn)
        return pd.read_sql_query(text(sql), conn, params=params)


def to_py(v):
    """Convierte un escalar de numpy/pandas al tipo nativo de Python equivalente.

    OBLIGATORIO antes de pasar cualquier valor derivado de un DataFrame o Serie a
    psycopg2. `numpy.float64` HEREDA de `float`, asi que psycopg2 lo acepta sin
    quejarse y lo serializa con `repr()` -- y en numpy 2.x `repr(np.float64(65.4))`
    devuelve la cadena `np.float64(65.4)`, que termina embebida en el SQL. Postgres
    la lee como una llamada a funcion y revienta con
    `InvalidSchemaName: schema "np" does not exist`.

    Con numpy 1.x el repr era `65.4` y esto pasaba desapercibido; se rompio al
    actualizar a numpy 2.x. Mismo problema con `np.int64` (repr `np.int64(3)`) y
    `np.bool_`. Ademas normaliza NaN/NaT/pd.NA a None (-> NULL en SQL).
    """
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        f = float(v)
        return None if pd.isna(f) else f
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, np.datetime64):
        ts = pd.Timestamp(v)
        return None if pd.isna(ts) else ts.to_pydatetime()
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.to_pydatetime()
    if v is pd.NaT or v is pd.NA:
        return None
    if isinstance(v, float) and pd.isna(v):
        return None
    return v


def _clean_params(params):
    """Aplica to_py() a cada valor de un dict de params (o de una lista de dicts)."""
    if isinstance(params, dict):
        return {k: to_py(v) for k, v in params.items()}
    if isinstance(params, (list, tuple)):
        if params and isinstance(params[0], dict):
            return [{k: to_py(v) for k, v in p.items()} for p in params]
        return type(params)(to_py(v) for v in params)
    return params


def execute_write(sql: str, params: dict) -> None:
    """Para forms del dashboard (invoice entry). Escribe y commit.

    `params` puede ser un dict (1 fila) o una LISTA de dicts: en ese caso corre
    executemany dentro de UNA sola transaccion, asi que o entran todas las filas o
    ninguna. Preferir eso a un for con varios execute_write, que deja estado a medio
    guardar si una fila falla.
    """
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL search_path TO silver, operational, public"))
        conn.execute(text(sql), _clean_params(params))


def execute_write_returning(sql: str, params: dict):
    """Como execute_write pero devuelve la 1a columna de la 1a fila (para RETURNING)."""
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL search_path TO silver, operational, public"))
        row = conn.execute(text(sql), _clean_params(params)).first()
        return row[0] if row else None


def replace_invoice_approvals(invoice_id: int, aprobaciones: list) -> None:
    """Reemplaza (delete + insert) los numeros de aprobacion de una factura,
    en una sola transaccion. `aprobaciones` = lista de strings (uno por numero)."""
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL search_path TO operational, public"))
        conn.execute(
            text("DELETE FROM operational.invoice_approvals WHERE invoice_id = :id"),
            {"id": int(invoice_id)},
        )
        rows = [{"id": int(invoice_id), "n": a.strip()}
                for a in aprobaciones if a and a.strip()]
        if rows:
            conn.execute(
                text("INSERT INTO operational.invoice_approvals "
                     "(invoice_id, numero_aprobacion) VALUES (:id, :n)"),
                rows,
            )


FORMAS_PAGO = ["Efectivo", "Voucher", "Cobro no presencial", "Transferencia"]


def replace_invoice_payments(invoice_id: int, pagos: list) -> None:
    """Reemplaza (delete + insert) los pagos de counter de una factura en una sola
    transaccion. `pagos` = lista de dicts {forma_pago, monto_cop, monto_usd}.
    El total de counter de la factura (invoices.monto_counter) = SUM(monto_cop)."""
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL search_path TO operational, public"))
        conn.execute(
            text("DELETE FROM operational.invoice_payments WHERE invoice_id = :id"),
            {"id": int(invoice_id)},
        )
        rows = [{"id": int(invoice_id), "f": p["forma_pago"],
                 "c": float(p["monto_cop"]),
                 "u": (float(p["monto_usd"]) if p.get("monto_usd") else None)}
                for p in pagos]
        if rows:
            conn.execute(
                text("INSERT INTO operational.invoice_payments "
                     "(invoice_id, forma_pago, monto_cop, monto_usd) VALUES (:id, :f, :c, :u)"),
                rows,
            )


def inject_styles():
    css = (ASSETS_DIR / "styles.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def render_header(subtitle: str = ""):
    sub_html = f"<span> &mdash; </span>{subtitle}" if subtitle else ""
    st.markdown(
        f"""
        <div class="sixt-header">
            <h1>TRUST{sub_html}</h1>
            <div class="badge">SIXT COLOMBIA</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def kpi(col, label: str, value, delta: str = ""):
    delta_html = f'<div class="kpi-delta">{delta}</div>' if delta else ""
    col.markdown(
        f"""
        <div class="kpi-card">
            <div class="kpi-label">{label}</div>
            <div class="kpi-value">{value}</div>
            {delta_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def section(title: str):
    st.markdown(f'<h3 class="section-title">{title}</h3>', unsafe_allow_html=True)


# -------- Formatos (estilo europeo: punto miles, coma decimales) ----------

def _european(num: float, decimals: int) -> str:
    # Python con coma miles -> swap a estilo europeo.
    s = f"{num:,.{decimals}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_money(value, currency: str = "USD", decimals: int = 2) -> str:
    """Formato europeo: $1.502.654,05 (USD) o $1.502.654 (COP por defecto)."""
    if value is None or pd.isna(value):
        return "-"
    if currency == "COP" and decimals == 2:
        decimals = 0
    return f"$ {_european(float(value), decimals)}"


def fmt_money_short(value, currency: str = "USD") -> str:
    """Escala legible en mil/mil millones. NUNCA 'billones' (eso seria 10^12)."""
    if value is None or pd.isna(value):
        return "-"
    v = float(value)
    a = abs(v)
    if a >= 1_000_000_000:
        return f"{_european(v / 1_000_000_000, 2)} mil millones"
    if a >= 1_000_000:
        return f"{_european(v / 1_000_000, 1)} millones"
    if a >= 1_000:
        return f"{_european(v / 1_000, 0)} mil"
    decimals = 0 if currency == "COP" else 2
    return f"$ {_european(v, decimals)}"


def fmt_int(value) -> str:
    if value is None or pd.isna(value):
        return "-"
    return _european(float(value), 0)


def fmt_pct(value, decimals: int = 1) -> str:
    if value is None or pd.isna(value):
        return "-"
    return f"{_european(float(value), decimals)} %"


# -------- TRM Banrep: la unica conversion USD->COP permitida --------------

@st.cache_data(ttl=600)
def get_trm_table() -> pd.DataFrame:
    """Devuelve TRM Banrep diaria. fecha viene como dt.date desde Postgres."""
    return load_query(
        "SELECT fecha, trm_cop_per_usd FROM dim_trm_diaria ORDER BY fecha"
    )


@st.cache_data(ttl=300)
def get_trm_hoy() -> tuple:
    """Devuelve (fecha, valor) de la TRM Banrep VIGENTE HOY (zona Colombia).

    NO la mas reciente en la tabla — Banrep publica la TRM de manana en la
    tarde del dia actual, asi que tomar MAX(fecha) mostraria la de manana.
    Filtramos fecha <= today-en-Colombia. Supabase corre en UTC; sin la
    conversion explicita, a partir de las 7 PM Colombia ya 'es manana' en
    UTC y el filtro brincaria de dia.
    """
    df = load_query(
        "SELECT fecha, trm_cop_per_usd FROM dim_trm_diaria "
        "WHERE fecha <= ((NOW() AT TIME ZONE 'America/Bogota')::date) "
        "ORDER BY fecha DESC LIMIT 1"
    )
    if df.empty:
        return (None, None)
    return (df["fecha"].iloc[0], float(df["trm_cop_per_usd"].iloc[0]))


def render_trm_today_sidebar() -> None:
    """Pinta el bloque TRM Hoy en la sidebar. Llamar al inicio de la sidebar."""
    fecha, valor = get_trm_hoy()
    if not fecha or valor is None:
        return
    # Formato europeo: $1.234,56
    valor_fmt = f"$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    st.sidebar.markdown(
        f"""
        <div style="background:#000000;padding:12px 14px;border-radius:6px;
                    border-left:4px solid #ff6900;margin-bottom:14px;
                    box-shadow:0 2px 6px rgba(0,0,0,0.15);">
            <div style="font-size:0.7rem;color:#bbbbbb;text-transform:uppercase;
                        letter-spacing:0.8px;font-weight:600;">TRM Hoy · Banrep</div>
            <div style="font-size:1.5rem;font-weight:700;color:#ffffff;
                        line-height:1.15;margin:4px 0 2px 0;
                        font-family:'Helvetica Neue', Arial, sans-serif;">
                {valor_fmt}
            </div>
            <div style="font-size:0.72rem;color:#cccccc;">
                vigente {fecha} &nbsp;·&nbsp; COP / USD
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def apply_trm(df: pd.DataFrame, trm_source: str, date_col: str,
              usd_cols: list, cop_cols_sixt: list) -> pd.DataFrame:
    """Devuelve copia de df con columnas COP recalculadas segun trm_source.

    trm_source = 'Banrep' -> usd_cols * TRM oficial del dia de date_col.
    trm_source != 'Banrep' -> deja cop_cols_sixt como vienen (legacy).

    Sobreescribe las columnas en cop_cols_sixt con USD * TRM Banrep del dia
    correspondiente. Si una fecha no esta en la TRM table (raro, hay 1 fila
    por dia calendario), forward-fill con la TRM mas reciente; ultimo fallback
    = TRM promedio del rango disponible.
    """
    out = df.copy()
    if trm_source != "Banrep":
        return out

    # --- Normaliza TRM table: ambos keys (TRM table) y values (df[date_col])
    # tienen que ser strings YYYY-MM-DD para que .map() encuentre matches.
    # Postgres devuelve DATE como dt.date; sin normalizar, la comparacion
    # str vs dt.date siempre falla -> rates=NaN -> COP=0.
    trm_df = get_trm_table().copy()
    trm_df["_fecha_str"] = pd.to_datetime(trm_df["fecha"]).dt.strftime("%Y-%m-%d")
    trm_df = trm_df.sort_values("_fecha_str")
    trm_lookup = dict(zip(trm_df["_fecha_str"], trm_df["trm_cop_per_usd"].astype(float)))

    dates_str = pd.to_datetime(out[date_col]).dt.strftime("%Y-%m-%d")
    rates = dates_str.map(trm_lookup).astype(float)

    if rates.isna().any():
        # Fallback: usar la TRM mas reciente conocida; si no hay nada, el promedio.
        last_trm = float(trm_df["trm_cop_per_usd"].iloc[-1]) if len(trm_df) else float("nan")
        mean_trm = float(trm_df["trm_cop_per_usd"].astype(float).mean()) if len(trm_df) else float("nan")
        rates = rates.fillna(last_trm).fillna(mean_trm)

    out["_trm_banrep"] = rates
    for usd_col, cop_col in zip(usd_cols, cop_cols_sixt):
        out[cop_col] = (out[usd_col].astype(float) * rates).round(0)
    return out


# -------- Selectores reusables --------------------------------------------

@st.cache_data(ttl=600)
def get_sedes() -> pd.DataFrame:
    """Sedes del filtro lateral: las ACTIVAS y RESERVABLES del catalogo de Sixt
    (dim_branches, mandante 409) + las que tienen contratos. Devuelve codigo + nombre.

    Hasta el 2026-10-19 salian SOLO de vw_rentals_resumen (sedes con contratos): una
    sede nueva sin rentas todavia (Cartagena, abierta el 9-sep-2026) no aparecia, y su
    usuario quedaba sin sede reconocida. brnc_bookable_flg = 1 deja afuera la oficina
    virtual 'COLOMBIA ZKST'."""
    return load_query(
        "SELECT codigo, nombre FROM ("
        "  SELECT brnc_code AS codigo, brnc_name AS nombre FROM dim_branches "
        "  WHERE mndt_code = 409 AND brnc_active_flg = 1 AND brnc_bookable_flg = 1 "
        "  UNION "
        "  SELECT DISTINCT sede_handover_codigo, sede_handover FROM vw_rentals_resumen "
        "  WHERE sede_handover IS NOT NULL"
        ") s ORDER BY nombre"
    )


@st.cache_data(ttl=600)
def get_fecha_range() -> tuple:
    df = load_query(
        "SELECT MIN(DATE(fecha_handover_real)) AS d_min, "
        "       MAX(DATE(fecha_handover_real)) AS d_max "
        "FROM vw_rentals_resumen WHERE rental_currency = 'USD'"
    )
    import datetime as dt

    def _to_date(v):
        # Postgres devuelve DATE como dt.date; SQLite legacy lo daba como str.
        # Aceptamos ambos para mantener compatibilidad.
        if isinstance(v, dt.date):
            return v
        if isinstance(v, dt.datetime):
            return v.date()
        return dt.date.fromisoformat(str(v))

    return _to_date(df["d_min"].iloc[0]), _to_date(df["d_max"].iloc[0])


@st.cache_data(ttl=600)
def get_acriss_options() -> list:
    df = load_query(
        "SELECT DISTINCT acriss_entregado FROM vw_rentals_resumen "
        "WHERE acriss_entregado IS NOT NULL AND rental_currency='USD' "
        "ORDER BY acriss_entregado"
    )
    return df["acriss_entregado"].tolist()


@st.cache_data(ttl=600)
def get_canal_options() -> list:
    df = load_query(
        "SELECT DISTINCT canal_principal FROM vw_rentals_resumen "
        "WHERE canal_principal IS NOT NULL AND rental_currency='USD' "
        "ORDER BY canal_principal"
    )
    return df["canal_principal"].tolist()


# =============================================================================
# Excel export
# =============================================================================
def xlsx_download_button(
    df: pd.DataFrame,
    file_name: str,
    label: str = "Descargar Excel (.xlsx)",
    sheet_name: str = "Datos",
    key: str | None = None,
) -> None:
    """Boton de descarga xlsx con datos crudos (numeros como numeros, no texto).

    El boton built-in de st.dataframe exporta CSV y no se puede cambiar.
    Esta helper agrega un boton aparte que exporta xlsx para que los usuarios
    no tengan que abrir el CSV en Excel y re-formatearlo.

    Datos crudos: floats/ints/dates pasan como tipo nativo a Excel para que
    se puedan filtrar, sumar y pivotear sin reformateo. Si la columna ya viene
    formateada como string (ej. fmt_money() aplicado antes), se exporta como
    string — para evitarlo, pasar el DataFrame ANTES de aplicar los formatos.

    Args:
        df: DataFrame a exportar (idealmente crudo, no formateado a string).
        file_name: nombre del archivo SIN extension. Se agrega .xlsx.
        label: texto del boton.
        sheet_name: nombre de la hoja en el Excel.
        key: key unica para el boton (necesaria si hay multiples en la pagina).
    """
    import io
    import datetime as _dt
    import math
    from decimal import Decimal

    if df is None or len(df) == 0:
        st.caption("Sin datos para exportar.")
        return

    # Sanitize df: openpyxl no acepta tz-aware datetimes, listas, dicts,
    # Decimal NaN/Inf, ni floats inf. Limpiamos columna por columna.
    safe = df.copy()
    for col in safe.columns:
        s = safe[col]

        # tz-aware datetimes: openpyxl no los soporta. Convertir a naive.
        if hasattr(s, "dt"):
            try:
                if getattr(s.dt, "tz", None) is not None:
                    safe[col] = s.dt.tz_localize(None)
                    continue
            except (AttributeError, TypeError):
                pass

        if s.dtype != object:
            continue

        # Object dtype: puede tener listas, dicts, Decimals raros, etc.
        def _clean_cell(v):
            if v is None:
                return None
            if isinstance(v, (list, tuple, set)):
                return ", ".join(str(x) for x in v) if v else None
            if isinstance(v, dict):
                return str(v)
            if isinstance(v, Decimal):
                if v.is_nan() or v.is_infinite():
                    return None
                return v
            if isinstance(v, float):
                if math.isnan(v) or math.isinf(v):
                    return None
                return v
            if isinstance(v, _dt.datetime) and v.tzinfo is not None:
                return v.replace(tzinfo=None)
            return v

        safe[col] = s.map(_clean_cell)

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        safe.to_excel(writer, index=False, sheet_name=sheet_name[:31])  # Excel: max 31 chars
    buf.seek(0)

    st.download_button(
        label=label,
        data=buf,
        file_name=f"{file_name}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=key,
    )
