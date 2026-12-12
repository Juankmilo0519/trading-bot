#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOT ACTIVO DE 15 MINUTOS (paper trading, experimental).

- Usa una cuenta PAPER de Alpaca aparte (dinero ficticio).
- Mira velas de 15 minutos de SPY.
- Compra cuando EMA9 > EMA21.
- Vende cuando EMA9 < EMA21, cuando toca un stop-loss del 1%,
  o al final del dia (ultima vela de 15:15).
- Manda aviso por Telegram en cada operacion.
- Al cierre manda una grafica, el resumen de ganancias/perdidas y el HTML.
- SIGUE ENCENDIDO cuando el mercado esta cerrado: revisa, avisa una vez
  por la manana y manda el reporte del cierre. Nunca opera en cerrado.

No toca el bot diario de SMA200 ni sus archivos.

Variables de entorno:
    ALPACA_API_KEY          clave de la cuenta paper NUEVA
    ALPACA_SECRET_KEY       secreto de la cuenta paper NUEVA
    ALPACA_SYMBOL           SPY por defecto
    ALPACA_BASE_URL         https://paper-api.alpaca.markets
    ALPACA_DATA_URL         https://data.alpaca.markets
    ALPACA_FEED             iex por defecto
    TELEGRAM_BOT_TOKEN      token del bot
    TELEGRAM_CHAT_ID        tu chat id

Prueba manual:
    python bot_15m.py --dry-run
    python bot_15m.py --report
"""

import argparse
import io
import json
import os
import time
from datetime import datetime, time as dtime, timedelta
from html import escape
from pathlib import Path
from string import Template
from zoneinfo import ZoneInfo

import pandas as pd
import requests

HERE = Path(__file__).parent
STATE_FILE = HERE / "bot15_state.json"
PORTFOLIO_FILE = HERE / "bot15_portfolio.csv"
TRADES_FILE = HERE / "bot15_trades.csv"
DASHBOARD_FILE = HERE / "bot15.html"

NY = ZoneInfo("America/New_York")
CO = ZoneInfo("America/Bogota")
SYMBOL = os.environ.get("ALPACA_SYMBOL", "SPY").upper()
FAST = int(os.environ.get("EMA_FAST", "9"))
SLOW = int(os.environ.get("EMA_SLOW", "21"))
STOP_LOSS = float(os.environ.get("STOP_LOSS", "0.01"))
NOTIONAL_PCT = float(os.environ.get("NOTIONAL_PCT", "0.95"))
STARTING_CASH = float(os.environ.get("STARTING_CASH", "25"))
ORDER_WAIT = float(os.environ.get("ORDER_WAIT", "1.5"))


# ---------------------------------------------------------------------------
# Formato espanol
# ---------------------------------------------------------------------------
def es_number(value: float, decimals: int = 2) -> str:
    s = f"{value:,.{decimals}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def money(value: float) -> str:
    return "$" + es_number(value)


def money_cop(value: float) -> str:
    return "$" + es_number(value, 0)


def signed_money(value: float) -> str:
    sign = "+" if value >= 0 else "-"
    return sign + money(abs(value))


def signed_money_cop(value: float) -> str:
    sign = "+" if value >= 0 else "-"
    return sign + money_cop(abs(value))


def signed_pct(value: float) -> str:
    return f"{value * 100:+.2f}%".replace(".", ",")


def usd_cop_rate() -> float:
    """Tasa USD/COP para el mensaje. Si falla, usa 4.000."""
    forced = os.environ.get("USD_COP", "").strip()
    if forced:
        try:
            rate = float(forced)
            if rate > 0:
                return rate
        except ValueError:
            pass
    try:
        resp = requests.get("https://open.er-api.com/v6/latest/USD", timeout=8)
        if resp.status_code == 200:
            rate = float(resp.json().get("rates", {}).get("COP", 0) or 0)
            if rate > 0:
                return rate
    except Exception as exc:
        print(f"(sin tasa USD/COP: {exc})")
    print("(usando tasa USD/COP de respaldo: 4.000)")
    return 4000.0


def now_ny() -> datetime:
    forced = os.environ.get("FORCE_NOW", "").strip()
    if forced:
        dt = datetime.fromisoformat(forced)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=NY)
        return dt.astimezone(NY)
    return datetime.now(NY)


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
def telegram_config():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
    return token, chat, base


def telegram_configured() -> bool:
    token, chat, _ = telegram_config()
    return bool(token and chat)


def _telegram_post(method: str, data: dict, files: dict | None = None) -> bool:
    token, _, base = telegram_config()
    if not token:
        return False
    try:
        resp = requests.post(
            f"{base}/bot{token}/{method}",
            data=data,
            files=files,
            timeout=60,
        )
        if resp.status_code >= 400:
            print(f"Telegram {method} error {resp.status_code}: {resp.text[:300]}")
            return False
        return True
    except Exception as exc:
        print(f"Telegram {method} no disponible: {exc}")
        return False


def send_text(text: str) -> bool:
    _, chat, _ = telegram_config()
    if not chat:
        return False
    return _telegram_post("sendMessage", {
        "chat_id": chat,
        "text": text[:4096],
        "disable_web_page_preview": True,
    })


def send_photo(png: bytes, caption: str) -> bool:
    _, chat, _ = telegram_config()
    if not chat:
        return False
    return _telegram_post(
        "sendPhoto",
        {"chat_id": chat, "caption": caption[:1024]},
        {"photo": ("grafica.png", png, "image/png")},
    )


def send_document(content: bytes, filename: str, caption: str) -> bool:
    _, chat, _ = telegram_config()
    if not chat:
        return False
    return _telegram_post(
        "sendDocument",
        {"chat_id": chat, "caption": caption[:1024]},
        {"document": (filename, content, "text/html")},
    )


# ---------------------------------------------------------------------------
# Cliente Alpaca
# ---------------------------------------------------------------------------
def trading_base() -> str:
    return os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")


def data_base() -> str:
    return os.environ.get("ALPACA_DATA_URL", "https://data.alpaca.markets").rstrip("/")


def headers() -> dict:
    return {
        "APCA-API-KEY-ID": os.environ.get("ALPACA_API_KEY", "").strip(),
        "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET_KEY", "").strip(),
    }


def api(method: str, path: str, **kwargs):
    resp = requests.request(
        method, trading_base() + path, headers=headers(), timeout=30, **kwargs
    )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Alpaca {method} {path} -> {resp.status_code}: {resp.text[:300]}"
        )
    if not resp.content:
        return None
    return resp.json()


def get_account() -> dict:
    return api("GET", "/v2/account")


def get_position(symbol: str):
    try:
        return api("GET", f"/v2/positions/{symbol}")
    except RuntimeError as exc:
        if "404" in str(exc):
            return None
        raise


def get_open_orders(symbol: str) -> list:
    data = api("GET", "/v2/orders", params={
        "status": "open", "limit": 100, "direction": "desc"
    })
    return [o for o in (data or []) if o.get("symbol") == symbol]


def place_order(payload: dict) -> dict:
    return api("POST", "/v2/orders", json=payload)


def get_clock() -> dict:
    try:
        return api("GET", "/v2/clock")
    except Exception as exc:
        print(f"No pude leer el reloj de Alpaca: {exc}")
        return {}


def market_status(now: datetime) -> tuple[bool, dict]:
    clock = get_clock()
    if "is_open" in clock:
        return bool(clock["is_open"]), clock
    fallback = now.weekday() < 5 and dtime(9, 30) <= now.time() < dtime(16, 0)
    return fallback, clock


def market_is_open(now: datetime) -> bool:
    return market_status(now)[0]


def minutes_to_close(clock: dict, now: datetime) -> float | None:
    """Minutos hasta el cierre segun Alpaca (sirve para cierres tempranos)."""
    raw = (clock or {}).get("next_close")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=NY)
    return (dt.astimezone(NY) - now).total_seconds() / 60.0


def next_open_text(clock: dict) -> str:
    """Texto legible de la proxima apertura (respeta feriados)."""
    raw = (clock or {}).get("next_open")
    if not raw:
        return "9:30 NY"
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return "9:30 NY"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=NY)
    return dt.astimezone(NY).strftime("%a %d %b, %H:%M NY")


# ---------------------------------------------------------------------------
# Datos de 15 minutos
# ---------------------------------------------------------------------------
def normalize_bars(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).lower() for c in df.columns]
    if "timestamp" not in df.columns:
        for alt in ("datetime", "fecha", "date", "time"):
            if alt in df.columns:
                df = df.rename(columns={alt: "timestamp"})
                break
    if "timestamp" not in df.columns:
        raise SystemExit("Los datos no traen columna de fecha/hora.")
    for col in ("open", "high", "low", "close", "volume"):
        if col not in df.columns:
            df[col] = 0.0
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"])
    if getattr(df["timestamp"].dt, "tz", None) is None:
        df["timestamp"] = df["timestamp"].dt.tz_localize(NY)
    else:
        df["timestamp"] = df["timestamp"].dt.tz_convert(NY)
    df = df.set_index("timestamp").sort_index()
    df = df[~df.index.duplicated(keep="last")]
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["close"])
    return df


def alpaca_bars(now: datetime) -> pd.DataFrame | None:
    start = (now - timedelta(days=5)).isoformat()
    end = now.isoformat()
    try:
        resp = requests.get(
            f"{data_base()}/v2/stocks/{SYMBOL}/bars",
            headers=headers(),
            params={
                "timeframe": "15Min",
                "start": start,
                "end": end,
                "limit": 1000,
                "adjustment": "raw",
                "feed": os.environ.get("ALPACA_FEED", "iex"),
                "sort": "asc",
            },
            timeout=30,
        )
        if resp.status_code != 200:
            print(f"Datos Alpaca {resp.status_code}: {resp.text[:200]}")
            return None
        bars = (resp.json() or {}).get("bars") or []
        if not bars:
            return None
        df = pd.DataFrame(bars).rename(columns={
            "t": "timestamp", "o": "open", "h": "high",
            "l": "low", "c": "close", "v": "volume",
        })
        return normalize_bars(df)
    except Exception as exc:
        print(f"Datos Alpaca no disponibles: {exc}")
        return None


def yfinance_bars() -> pd.DataFrame | None:
    try:
        import yfinance as yf

        raw = yf.download(
            SYMBOL, period="5d", interval="15m",
            auto_adjust=True, progress=False,
        )
        if raw is None or raw.empty:
            return None
        if isinstance(raw.columns, pd.MultiIndex):
            raw.columns = raw.columns.get_level_values(0)
        raw = raw.reset_index()
        return normalize_bars(raw)
    except Exception as exc:
        print(f"Datos Yahoo no disponibles: {exc}")
        return None


def get_bars(now: datetime) -> pd.DataFrame:
    path = os.environ.get("BARS_FILE", "").strip()
    if path:
        df = normalize_bars(pd.read_csv(path))
    else:
        df = alpaca_bars(now)
        if df is None or df.empty:
            df = yfinance_bars()
    if df is None or df.empty:
        raise SystemExit(f"No pude obtener velas de 15 minutos para {SYMBOL}.")

    # Quitar la vela que todavia no ha cerrado.
    last_start = df.index[-1]
    if last_start + pd.Timedelta(minutes=15) > pd.Timestamp(now):
        df = df.iloc[:-1]
    if len(df) < SLOW + 2:
        raise SystemExit(
            f"Necesito al menos {SLOW + 2} velas de 15 minutos y solo hay {len(df)}."
        )
    return df


# ---------------------------------------------------------------------------
# Indicadores y estado
# ---------------------------------------------------------------------------
def indicators(df: pd.DataFrame) -> dict:
    close = df["close"].astype(float)
    ema_fast = close.ewm(span=FAST, adjust=False).mean()
    ema_slow = close.ewm(span=SLOW, adjust=False).mean()
    price = float(close.iloc[-1])
    fast = float(ema_fast.iloc[-1])
    slow = float(ema_slow.iloc[-1])
    bar_time = df.index[-1]
    return {
        "price": price,
        "fast": fast,
        "slow": slow,
        "signal": 1 if fast > slow else 0,
        "bar_time": bar_time,
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
    }


def read_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def new_state(equity: float, position, account: dict | None = None) -> dict:
    entry = None
    if position:
        entry = float(position.get("avg_entry_price", 0) or 0) or None
    # El capital inicial NO es la cartera de hoy: si ya hay una posicion,
    # usar la cartera de hoy haria que la ganancia/perdida total empezara en 0.
    # El valor normal es STARTING_CASH (25 USD por defecto, ~100.000 COP).
    starting = STARTING_CASH
    if starting <= 0:
        starting = float((account or {}).get("last_equity", 0) or equity or 0)
    return {
        "ticker": SYMBOL,
        "starting_cash": starting,
        "last_signal": 0,
        "last_date": None,
        "last_report_date": None,
        "last_heartbeat_date": None,
        "entry_price": entry,
        "entry_time": None,
    }


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def append_trade(row: dict) -> None:
    df = pd.DataFrame([row])
    header = not TRADES_FILE.exists()
    df.to_csv(TRADES_FILE, mode="a", header=header, index=False)


def append_portfolio(row: dict) -> None:
    if PORTFOLIO_FILE.exists():
        old = pd.read_csv(PORTFOLIO_FILE)
        if "fecha" in old.columns:
            old = old[old["fecha"] != row["fecha"]]
    else:
        old = pd.DataFrame()
    new = pd.concat([old, pd.DataFrame([row])], ignore_index=True)
    new.to_csv(PORTFOLIO_FILE, index=False)


def read_trades() -> pd.DataFrame:
    if not TRADES_FILE.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(TRADES_FILE)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def read_portfolio() -> pd.DataFrame:
    if not PORTFOLIO_FILE.exists():
        return pd.DataFrame()
    try:
        df = pd.read_csv(PORTFOLIO_FILE)
        if "fecha" in df.columns:
            df["fecha"] = pd.to_datetime(df["fecha"], errors="coerce")
            df = df.dropna(subset=["fecha"]).sort_values("fecha")
        return df
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def portfolio_row(now: datetime, ind: dict, qty: float,
                  cash: float, equity: float) -> dict:
    return {
        "fecha": now.strftime("%Y-%m-%d %H:%M"),
        "ticker": SYMBOL,
        "precio": round(ind["price"], 4),
        "ema_fast": round(ind["fast"], 4),
        "ema_slow": round(ind["slow"], 4),
        "senal": "INVERTIDO" if qty > 0 else "EFECTIVO",
        "acciones": round(qty, 6),
        "efectivo": round(cash, 2),
        "valor_cartera": round(equity, 2),
    }


# ---------------------------------------------------------------------------
# Panel HTML
# ---------------------------------------------------------------------------
def sparkline_svg(values, width: int = 640, height: int = 160, pad: int = 14) -> str:
    if not values:
        return '<p class="muted">Aun no hay datos suficientes para el grafico.</p>'
    if len(values) == 1:
        values = [values[0], values[0]]
    lo, hi = min(values), max(values)
    span = (hi - lo) or (abs(hi) * 0.01) or 1.0
    n = len(values)
    x0, x1 = pad, width - pad
    y0, y1 = pad, height - pad

    def X(i: int) -> float:
        return x0 + (x1 - x0) * i / (n - 1)

    def Y(v: float) -> float:
        return y1 - (y1 - y0) * (v - lo) / span

    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(values))
    area = f"{X(0):.1f},{y1:.1f} " + pts + f" {X(n - 1):.1f},{y1:.1f}"
    color = "#22c55e" if values[-1] >= values[0] else "#ef4444"
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Evolucion de la cartera">'
        f'<polygon points="{area}" fill="{color}" opacity="0.10"/>'
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.5" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        "</svg>"
    )


DASHBOARD_TEMPLATE = Template(
    """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bot activo 15 min - $ticker</title>
<style>
:root{--bg:#0b1220;--card:#151f33;--line:#24324a;--txt:#e6edf7;--mut:#8ba0bd;--up:#22c55e;--down:#ef4444;--warn:#f59e0b}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--txt);-webkit-font-smoothing:antialiased}
main{max-width:720px;margin:0 auto;padding:18px 14px 40px}
header h1{font-size:20px;margin:6px 0 2px}
header .sub{margin:0 0 16px;color:var(--mut);font-size:13px}
.hero{background:linear-gradient(135deg,#12213c,#0f1a2e);border:1px solid var(--line);border-radius:18px;padding:20px;margin-bottom:14px}
.hero .label{color:var(--mut);font-size:12px;letter-spacing:.04em;text-transform:uppercase}
.hero .value{font-size:38px;font-weight:700;margin:6px 0 2px;letter-spacing:-.02em}
.hero .delta{font-size:15px;font-weight:600}
.up{color:var(--up)} .down{color:var(--down)} .flat{color:var(--mut)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:14px}
.grid .card{margin-bottom:0}
.k{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em;margin-bottom:8px}
.v{font-size:20px;font-weight:700}
.hint{color:var(--mut);font-size:12px;margin-top:6px}
.big-hint{font-size:15px;line-height:1.5;margin:0}
.badge{display:inline-block;padding:5px 11px;border-radius:999px;font-size:13px;font-weight:700}
.badge.cash{background:rgba(245,158,11,.15);color:var(--warn)}
.badge.in{background:rgba(34,197,94,.15);color:var(--up)}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{text-align:left;padding:7px 5px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-weight:600}
td.r,th.r{text-align:right}
.muted{color:var(--mut);font-size:13px;margin:0}
footer{margin-top:8px;color:var(--mut);font-size:12px;line-height:1.5}
.warn{color:var(--warn)}
svg{width:100%;height:auto;display:block}
@media(max-width:380px){.grid{grid-template-columns:1fr}.hero .value{font-size:32px}table{font-size:11px}}
</style>
</head>
<body>
<main>
  <header>
    <h1>Bot activo 15 min</h1>
    <p class="sub">$ticker - EMA $fast / $slow - paper trading (dinero ficticio)</p>
  </header>

  <section class="hero">
    <div class="label">Valor de la cartera</div>
    <div class="value">$valor</div>
    <div class="delta $delta_class">$rentabilidad desde el inicio</div>
  </section>

  <div class="grid">
    <div class="card">
      <div class="k">Estado</div>
      <div class="v"><span class="badge $badge_class">$estado</span></div>
      <div class="hint">$efectivo_texto</div>
    </div>
    <div class="card">
      <div class="k">Hoy</div>
      <div class="v $delta_class">$pnl_hoy</div>
      <div class="hint">$ops_hoy operaciones hoy</div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <div class="k">Precio</div>
      <div class="v">$precio</div>
      <div class="hint">EMA $fast: $ema_fast</div>
    </div>
    <div class="card">
      <div class="k">EMA $slow</div>
      <div class="v">$ema_slow</div>
      <div class="hint">$senal_texto</div>
    </div>
  </div>

  <section class="card">
    <div class="k">Que hara</div>
    <p class="big-hint">$accion_futura</p>
  </section>

  <section class="card">
    <div class="k">Evolucion de la cartera</div>
    $svg
  </section>

  <section class="card">
    <div class="k">Ultimas operaciones</div>
    $tabla
  </section>

  <footer>
    <p>Actualizado: $updated</p>
    <p class="warn">Estrategia experimental de 15 minutos. Paper trading con dinero ficticio. No es asesoramiento financiero.</p>
  </footer>
</main>
</body>
</html>
"""
)


def write_dashboard(now: datetime, state: dict, ind: dict, qty: float,
                    cash: float, equity: float, daily_pl: float,
                    daily_pct: float) -> None:
    hist = read_portfolio()
    trades = read_trades()
    starting_cash = float(state.get("starting_cash") or equity)
    total_pl = equity - starting_cash
    total_pct = total_pl / starting_cash if starting_cash else 0.0
    delta_class = "up" if total_pl > 0 else ("down" if total_pl < 0 else "flat")

    values = []
    if "valor_cartera" in hist.columns:
        values = hist["valor_cartera"].astype(float).tolist()[-120:]
    svg = sparkline_svg(values)

    if qty > 0:
        entry = state.get("entry_price")
        efectivo_texto = f"{es_number(qty, 4)} acciones - efectivo {money(cash)}"
        if entry:
            efectivo_texto += f" - entrada {money(float(entry))}"
        estado, badge_class = "INVERTIDO", "in"
        accion_futura = (
            f"Vendera {SYMBOL} si EMA{FAST} cae por debajo de EMA{SLOW}, "
            f"si toca el stop-loss del {STOP_LOSS * 100:.1f}%, o al cierre."
        )
    else:
        efectivo_texto = f"Todo en efectivo ({money(cash)})"
        estado, badge_class = "EN EFECTIVO", "cash"
        accion_futura = (
            f"Comprara {SYMBOL} si EMA{FAST} esta por encima de EMA{SLOW}. "
            f"Vuelve a revisar cada 15 minutos."
        )

    if trades.empty:
        tabla = ('<p class="muted">Todavia no hay operaciones. '
                 "El bot comprara cuando se cumpla la senal.</p>")
    else:
        rows = []
        for _, r in trades.tail(10).iloc[::-1].iterrows():
            accion = str(r.get("accion", ""))
            cls = "up" if accion == "COMPRA" else "down"
            pnl = r.get("pnl", "")
            try:
                pnl_txt = signed_money(float(pnl)) if str(pnl) not in ("", "nan") else ""
            except (TypeError, ValueError):
                pnl_txt = ""
            motivo = str(r.get("motivo", ""))
            if pnl_txt:
                motivo = f"{motivo} ({pnl_txt})"
            rows.append(
                f"<tr><td>{escape(str(r.get('hora', '')))}</td>"
                f'<td class="{cls}">{escape(accion)}</td>'
                f"<td class='r'>{money(float(r.get('precio', 0)))}</td>"
                f"<td class='r'>{money(float(r.get('importe', 0)))}</td>"
                f"<td>{escape(motivo)}</td></tr>"
            )
        tabla = (
            "<table><thead><tr><th>Hora</th><th>Accion</th>"
            "<th class='r'>Precio</th><th class='r'>Importe</th><th>Motivo</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )

    senal_texto = f"EMA{FAST} {'>' if ind['signal'] else '<'} EMA{SLOW}"
    today = now.date().isoformat()
    ops_hoy = 0
    if not trades.empty and "fecha" in trades.columns:
        ops_hoy = int((trades["fecha"].astype(str) == today).sum())

    doc = DASHBOARD_TEMPLATE.substitute(
        ticker=escape(SYMBOL),
        fast=FAST,
        slow=SLOW,
        valor=money(equity),
        rentabilidad=signed_pct(total_pct),
        delta_class=delta_class,
        badge_class=badge_class,
        estado=estado,
        efectivo_texto=escape(efectivo_texto),
        pnl_hoy=f"{signed_money(daily_pl)} ({signed_pct(daily_pct)})",
        ops_hoy=ops_hoy,
        precio=money(ind["price"]),
        ema_fast=money(ind["fast"]),
        ema_slow=money(ind["slow"]),
        senal_texto=senal_texto,
        accion_futura=escape(accion_futura),
        svg=svg,
        tabla=tabla,
        updated=escape(now.strftime("%Y-%m-%d %H:%M") + " NY"),
    )
    DASHBOARD_FILE.write_text(doc, encoding="utf-8")


# ---------------------------------------------------------------------------
# Grafica PNG para Telegram
# ---------------------------------------------------------------------------
def build_chart(hist: pd.DataFrame, bars: pd.DataFrame, starting_cash: float) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    bg, card = "#0b1220", "#151f33"
    txt, mut, grid = "#e6edf7", "#8ba0bd", "#24324a"
    up, blue, amber = "#22c55e", "#60a5fa", "#f59e0b"

    fig = plt.figure(figsize=(8.0, 5.8), dpi=150, constrained_layout=True)
    fig.patch.set_facecolor(bg)
    gs = fig.add_gridspec(2, 1, height_ratios=[1.15, 1.0], hspace=0.38)
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1])
    for ax in (ax1, ax2):
        ax.set_facecolor(bg)
        ax.tick_params(colors=mut, labelsize=8)
        for spine in ax.spines.values():
            spine.set_color(grid)
        ax.grid(color=grid, alpha=0.55, linewidth=0.6)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"${x:,.0f}"))

    if not hist.empty and "valor_cartera" in hist.columns and len(hist) >= 2:
        h = hist.tail(120)
        vals = h["valor_cartera"].astype(float)
        ax1.plot(h["fecha"], vals, color=up, linewidth=2.2, label="Cartera")
        ax1.fill_between(h["fecha"], vals, starting_cash, color=up, alpha=0.10)
        ax1.axhline(starting_cash, color=mut, linestyle="--",
                    linewidth=1.0, label="Capital inicial")
        ax1.legend(loc="upper left", fontsize=8, facecolor=card,
                   edgecolor=grid, labelcolor=txt)
    elif not hist.empty and "valor_cartera" in hist.columns:
        bar_vals = [starting_cash, float(hist["valor_cartera"].iloc[-1])]
        ax1.bar(["Inicio", "Hoy"], bar_vals, color=[mut, up], width=0.5)
    else:
        ax1.text(0.5, 0.5, "Sin historial de cartera", ha="center",
                 va="center", color=mut, transform=ax1.transAxes)
        ax1.set_xticks([])

    if not hist.empty and "valor_cartera" in hist.columns:
        lo = min(float(hist["valor_cartera"].min()), starting_cash)
        hi = max(float(hist["valor_cartera"].max()), starting_cash)
        pad = max((hi - lo) * 0.15, abs(hi) * 0.003, 1.0)
        ax1.set_ylim(lo - pad, hi + pad)
    ax1.set_title(f"{SYMBOL} · Bot activo 15 min", color=txt,
                  fontsize=12, loc="left", pad=9)
    ax1.set_ylabel("Cartera", color=mut, fontsize=8)
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))

    if bars is not None and not bars.empty and len(bars) >= 2:
        recent = bars.tail(2 * 26).copy()
        close = recent["close"].astype(float)
        ef = close.ewm(span=FAST, adjust=False).mean()
        es = close.ewm(span=SLOW, adjust=False).mean()
        ax2.plot(recent.index, close, color=blue, linewidth=1.5, label="Precio")
        ax2.plot(recent.index, ef, color=up, linewidth=1.2,
                 label=f"EMA {FAST}")
        ax2.plot(recent.index, es, color=amber, linewidth=1.2,
                 label=f"EMA {SLOW}")
        ax2.legend(loc="upper left", fontsize=8, facecolor=card,
                   edgecolor=grid, labelcolor=txt)
        ax2.set_title(f"{SYMBOL} · precio y medias", color=txt,
                      fontsize=9, loc="left")
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    else:
        ax2.text(0.5, 0.5, "Sin historial de precio", ha="center",
                 va="center", color=mut, transform=ax2.transAxes)
        ax2.set_xticks([])

    fig.autofmt_xdate(rotation=0, ha="center")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=bg, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Avisos y reporte
# ---------------------------------------------------------------------------
def send_trade_alert(action: str, reason: str, price: float, amount: float,
                     shares: float, equity: float, starting_cash: float,
                     now: datetime, pnl: float | None = None) -> None:
    if not telegram_configured():
        return
    emoji = "🟢" if action == "COMPRA" else "🔴"
    rent = (equity / starting_cash - 1.0) if starting_cash else 0.0
    lines = [
        f"⚡ Bot activo 15 min · {SYMBOL}",
        "",
        f"{emoji} {action}",
        f"Hora: {now.strftime('%H:%M')} NY",
        f"Precio: {money(price)}",
        f"Importe: {money(amount)}",
        f"Acciones: {shares:.4f}",
        f"Motivo: {reason}",
    ]
    if pnl is not None:
        lines.append(f"Resultado: {signed_money(pnl)}")
    lines += ["", f"Cartera: {money(equity)} ({signed_pct(rent)})"]
    send_text("\n".join(lines))


def daily_metrics(state: dict, account: dict, position, ind: dict,
                  now: datetime) -> dict:
    equity = float(account.get("equity", 0.0) or 0.0)
    cash = float(account.get("cash", 0.0) or 0.0)
    qty = float(position.get("qty", 0.0)) if position else 0.0
    starting_cash = float(state.get("starting_cash") or equity or STARTING_CASH)
    total_pl = equity - starting_cash
    total_pct = total_pl / starting_cash if starting_cash else 0.0

    last_equity = float(account.get("last_equity", 0.0) or 0.0)
    if last_equity > 0:
        daily_pl = equity - last_equity
        daily_pct = daily_pl / last_equity
    else:
        hist = read_portfolio()
        today = now.date()
        daily_pl, daily_pct = 0.0, 0.0
        if not hist.empty and "valor_cartera" in hist.columns:
            prev = hist[hist["fecha"].dt.date < today]
            if not prev.empty:
                base = float(prev["valor_cartera"].iloc[-1])
                daily_pl = equity - base
                daily_pct = daily_pl / base if base else 0.0

    entry_price = state.get("entry_price")
    if position and not entry_price:
        entry_price = float(position.get("avg_entry_price", 0) or 0) or None
    unrealized = None
    if position:
        unrealized = float(position.get("unrealized_pl", 0) or 0)

    trades = read_trades()
    today = now.date().isoformat()
    buys_today = sells_today = 0.0
    buy_count = sell_count = ops_hoy = 0
    if not trades.empty and "fecha" in trades.columns:
        day = trades[trades["fecha"].astype(str).str[:10] == today]
        for _, row in day.iterrows():
            action = str(row.get("accion", "")).upper()
            amount = float(row.get("importe", 0.0) or 0.0)
            if action.startswith("COMPRA"):
                buys_today += amount
                buy_count += 1
            elif action.startswith("VENTA"):
                sells_today += amount
                sell_count += 1
        ops_hoy = buy_count + sell_count

    return {
        "equity": equity,
        "cash": cash,
        "qty": qty,
        "starting_cash": starting_cash,
        "total_pl": total_pl,
        "total_pct": total_pct,
        "daily_pl": daily_pl,
        "daily_pct": daily_pct,
        "entry_price": entry_price,
        "unrealized": unrealized,
        "buys_today": buys_today,
        "sells_today": sells_today,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "ops_hoy": ops_hoy,
    }


def send_daily_report(state: dict, account: dict, position, ind: dict,
                      bars: pd.DataFrame, now: datetime,
                      force: bool = False) -> None:
    m = daily_metrics(state, account, position, ind, now)
    append_portfolio(portfolio_row(now, ind, m["qty"], m["cash"], m["equity"]))
    write_dashboard(now, state, ind, m["qty"], m["cash"], m["equity"],
                    m["daily_pl"], m["daily_pct"])
    hist = read_portfolio()
    png = build_chart(hist, bars, m["starting_cash"])

    now_co = now.astimezone(CO)
    rate = usd_cop_rate()
    lines = [
        f"📊 {SYMBOL} · Alpaca paper",
        f"📅 {now_co.strftime('%Y-%m-%d · %I:%M %p')} (Colombia)",
        "",
        f"💼 Cartera: {money(m['equity'])}",
        f"💵 Efectivo: {money(m['cash'])}",
        f"📈 Total: {signed_money(m['total_pl'])} ({signed_pct(m['total_pct'])})",
        f"📉 Hoy: {signed_money(m['daily_pl'])} ({signed_pct(m['daily_pct'])})",
        f"🇨🇴 En pesos: {money_cop(m['equity'] * rate)} COP "
        f"(total {signed_money_cop(m['total_pl'] * rate)} COP, "
        f"hoy {signed_money_cop(m['daily_pl'] * rate)} COP)",
        "",
        f"Estado: {'INVERTIDO' if m['qty'] > 0 else 'EN EFECTIVO'}",
        f"Señal: EMA {FAST} {money(ind['fast'])} "
        f"{'>' if ind['signal'] else '<'} EMA {SLOW} {money(ind['slow'])}",
        "",
        f"🛒 Compró hoy: {money(m['buys_today'])} ({m['buy_count']})",
        f"💰 Vendió hoy: {money(m['sells_today'])} ({m['sell_count']})",
        f"🔁 Operaciones hoy: {m['ops_hoy']}",
    ]
    if m["qty"] > 0:
        lines += ["", f"📌 Posición: {es_number(m['qty'], 4)} acciones"]
        if m["entry_price"]:
            lines.append(f"Entrada: {money(m['entry_price'])}")
        if m["unrealized"] is not None:
            lines.append(f"P&L abierto: {signed_money(m['unrealized'])}")
    lines += ["", "Paper trading (dinero ficticio)."]
    caption = "\n".join(lines)

    print("\n===== REPORTE 15 MIN =====")
    print(caption)
    print(f"Grafica: {len(png) / 1024:.1f} KB")

    if telegram_configured():
        if send_photo(png, caption):
            print("Grafica enviada a Telegram.")
        else:
            print("No se pudo enviar la grafica; envio el texto.")
            send_text(caption)
        if DASHBOARD_FILE.exists():
            html_bytes = DASHBOARD_FILE.read_bytes()
            filename = f"activo_{SYMBOL}_{now.date().isoformat()}.html"
            if send_document(html_bytes, filename,
                             "📄 Panel del bot activo · abrelo con Chrome"):
                print(f"Panel HTML enviado ({len(html_bytes) / 1024:.1f} KB).")
            else:
                print("No se pudo enviar el panel HTML.")
    else:
        print("Telegram no configurado; no se envio el reporte.")

    state.update({
        "cash": m["cash"],
        "shares": m["qty"],
        "last_signal": ind["signal"],
        "last_date": now.date().isoformat(),
        "last_report_date": now.date().isoformat(),
        "entry_price": m["entry_price"] if m["qty"] > 0 else None,
    })
    save_state(state)


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Bot activo de 15 minutos.")
    parser.add_argument("--dry-run", action="store_true",
                        help="No envia ordenes, solo muestra lo que haria")
    parser.add_argument("--report", action="store_true",
                        help="Envia el reporte diario ahora")
    args = parser.parse_args()

    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        raise SystemExit(
            "Faltan ALPACA_API_KEY y ALPACA_SECRET_KEY de la cuenta paper nueva."
        )

    now = now_ny()
    print(f"\n===== BOT 15 MIN · {now.isoformat()} =====")

    state = read_state()
    account = get_account()
    position = get_position(SYMBOL)
    equity = float(account.get("equity", 0.0) or 0.0)
    cash = float(account.get("cash", 0.0) or 0.0)
    buying_power = float(account.get("buying_power", cash) or cash)
    qty = float(position.get("qty", 0.0)) if position else 0.0

    # Seguro: si la cuenta paper tiene mucho mas dinero del configurado,
    # es probable que sea la cuenta equivocada o que falte resetearla.
    # Asi evitamos comprar $95.000 cuando queremos simular solo $25.
    if STARTING_CASH > 0 and equity > STARTING_CASH * 100:
        raise SystemExit(
            f"La cuenta paper tiene ${equity:,.2f} pero este bot esta configurado "
            f"para ${STARTING_CASH:,.2f}. Resetea la cuenta paper NUEVA al capital "
            f"correcto en Alpaca (Reset) y genera claves nuevas. El bot diario "
            f"puede seguir con su cuenta aparte."
        )

    if not state or state.get("ticker") != SYMBOL:
        state = new_state(equity, position, account)
        save_state(state)
        print("Estado inicial creado.")
    else:
        if not state.get("starting_cash"):
            state["starting_cash"] = STARTING_CASH
        if position and not state.get("entry_price"):
            state["entry_price"] = float(position.get("avg_entry_price", 0) or 0) or None

    # Reporte manual (tambien sirve para probar Telegram)
    if args.report:
        bars = get_bars(now)
        ind = indicators(bars)
        send_daily_report(state, account, position, ind, bars, now, force=True)
        return

    is_open, clock = market_status(now)
    if not is_open:
        today = now.date().isoformat()
        # El bot sigue encendido aunque el mercado este cerrado.
        # Solo manda UN aviso por la manana y el reporte del cierre.
        if now.time() >= dtime(16, 15) and state.get("last_report_date") != today:
            try:
                bars = get_bars(now)
                ind = indicators(bars)
            except SystemExit as exc:
                print(f"No pude leer las velas para el reporte: {exc}")
            else:
                # Solo es el reporte de hoy si la ultima vela es de hoy.
                # En feriados o fines de semana la ultima vela es de otro dia.
                if ind["bar_time"].date().isoformat() == today:
                    send_daily_report(state, account, position, ind, bars, now)
                    print("Reporte de cierre enviado.")
                    return

        if (now.weekday() < 5
                and dtime(8, 0) <= now.time() < dtime(9, 30)
                and state.get("last_heartbeat_date") != today):
            starting = float(state.get("starting_cash") or equity or STARTING_CASH)
            rent = (equity / starting - 1.0) if starting else 0.0
            msg = "\n".join([
                f"⚡ Bot activo 15 min · {SYMBOL}",
                "El mercado está cerrado. El bot está encendido.",
                f"Próxima apertura: {next_open_text(clock)}.",
                "Solo comprará/venderá cuando abra.",
                f"Cartera: {money(equity)} ({signed_pct(rent)})",
            ])
            if telegram_configured() and send_text(msg):
                state["last_heartbeat_date"] = today
                save_state(state)
                print("Aviso de apertura enviado a Telegram.")
            else:
                print("Mercado cerrado. (Sin aviso de apertura: Telegram no configurado o falló.)")
            return

        print("Mercado cerrado. El bot sigue activo; espera la apertura.")
        return

    if now.time() < dtime(9, 45):
        print("Esperando la primera vela cerrada de 15 minutos...")
        return

    bars = get_bars(now)
    ind = indicators(bars)
    bar_time = ind["bar_time"].time()
    allow_entry = bar_time < dtime(15, 15)
    force_exit = bar_time >= dtime(15, 15)
    # En dias de cierre temprano (ej. 13:00 NY) no esperamos a las 15:15.
    mins_close = minutes_to_close(clock, now)
    if mins_close is not None and 0 <= mins_close <= 30:
        force_exit = True
    desired_long = ind["signal"] == 1

    entry_price = state.get("entry_price")
    if position and not entry_price:
        entry_price = float(position.get("avg_entry_price", 0) or 0) or None

    action = None
    reason = ""
    if qty > 0:
        if force_exit:
            action, reason = "VENTA", "cierre del dia"
        elif not desired_long:
            action, reason = "VENTA", f"EMA{FAST} < EMA{SLOW}"
        elif entry_price and ind["price"] <= float(entry_price) * (1 - STOP_LOSS):
            action, reason = "VENTA", f"stop-loss {STOP_LOSS * 100:.1f}%"
    else:
        if allow_entry and desired_long:
            action, reason = "COMPRA", f"EMA{FAST} > EMA{SLOW}"

    print(f"Vela: {ind['bar_time']} | precio {ind['price']:.2f}")
    print(f"EMA{FAST}: {ind['fast']:.2f} | EMA{SLOW}: {ind['slow']:.2f}")
    print(f"Posicion: {qty:.4f} acciones | efectivo: ${cash:,.2f}")
    print(f"Accion: {action or 'nada'} {('- ' + reason) if reason else ''}")

    today = now.date().isoformat()
    first_today = state.get("last_date") != today

    if action is None:
        if first_today:
            state.update({
                "cash": cash,
                "shares": qty,
                "last_signal": ind["signal"],
                "last_date": today,
                "entry_price": entry_price,
            })
            save_state(state)
            append_portfolio(portfolio_row(now, ind, qty, cash, equity))
            daily_pl = equity - float(account.get("last_equity", equity) or equity)
            daily_pct = daily_pl / float(account.get("last_equity", equity) or equity) if account.get("last_equity") else 0.0
            write_dashboard(now, state, ind, qty, cash, equity, daily_pl, daily_pct)
            print("Primera revision del dia guardada.")
        else:
            print("Sin operacion en esta vela.")
        return

    pending = get_open_orders(SYMBOL)
    if pending:
        print(f"Hay una orden pendiente ({pending[0].get('side')}). No hago nada.")
        return

    if args.dry_run:
        print("DRY-RUN: no se envia la orden.")
        return

    order = None
    amount = 0.0
    shares = 0.0
    pnl = None
    if action == "COMPRA":
        amount = round(min(cash, buying_power) * NOTIONAL_PCT, 2)
        if amount < 1.0:
            print("Efectivo insuficiente para comprar.")
            return
        order = place_order({
            "symbol": SYMBOL,
            "notional": f"{amount:.2f}",
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
        })
        shares = amount / ind["price"] if ind["price"] else 0.0
    else:
        if qty <= 0:
            print("No hay acciones para vender.")
            return
        pnl = float(position.get("unrealized_pl", 0) or 0) if position else None
        shares = qty
        amount = qty * ind["price"]
        order = place_order({
            "symbol": SYMBOL,
            "qty": f"{qty:.9f}",
            "side": "sell",
            "type": "market",
            "time_in_force": "day",
        })

    if ORDER_WAIT > 0:
        time.sleep(ORDER_WAIT)
    account = get_account()
    position = get_position(SYMBOL)
    equity_now = float(account.get("equity", equity) or equity)
    cash_now = float(account.get("cash", cash) or cash)
    qty_now = float(position.get("qty", 0.0)) if position else 0.0

    fill_price = ind["price"]
    if action == "COMPRA" and position:
        fill_price = float(position.get("avg_entry_price", 0) or 0) or fill_price
        if qty_now > qty:
            shares = qty_now - qty
    if action == "VENTA" and position:
        fill_price = float(position.get("current_price", 0) or 0) or fill_price
    if action == "VENTA":
        amount = shares * fill_price

    append_trade({
        "fecha": today,
        "hora": now.strftime("%H:%M"),
        "ticker": SYMBOL,
        "accion": action,
        "precio": round(fill_price, 4),
        "acciones": round(shares, 6),
        "importe": round(amount, 2),
        "coste": 0.0,
        "motivo": reason,
        "pnl": round(pnl, 2) if pnl is not None else "",
    })

    state.update({
        "cash": cash_now,
        "shares": qty_now,
        "last_signal": ind["signal"],
        "last_date": today,
        "entry_price": fill_price if action == "COMPRA" and qty_now > 0 else None,
        "entry_time": now.isoformat() if action == "COMPRA" else None,
    })
    if action == "COMPRA":
        state["entry_price"] = fill_price
    save_state(state)
    append_portfolio(portfolio_row(now, ind, qty_now, cash_now, equity_now))
    daily_pl = equity_now - float(account.get("last_equity", equity_now) or equity_now)
    last_eq = float(account.get("last_equity", 0) or 0)
    daily_pct = daily_pl / last_eq if last_eq else 0.0
    write_dashboard(now, state, ind, qty_now, cash_now, equity_now,
                    daily_pl, daily_pct)
    send_trade_alert(action, reason, fill_price, amount, shares,
                     equity_now, float(state.get("starting_cash") or equity_now),
                     now, pnl)

    if order is not None:
        print(f"Orden enviada: {order.get('id')} ({action}).")
    print(f"Acciones ahora: {qty_now:.4f} | efectivo: ${cash_now:,.2f}")
    print(f"Cartera: ${equity_now:,.2f}")
    print(f"Panel: {DASHBOARD_FILE.name}")


if __name__ == "__main__":
    main()
