#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOT INTRADIA en cuenta PAPER de Alpaca (dinero ficticio).

Se ejecuta cada hora (GitHub Actions) y en cada ejecucion:
  1. Comprueba que el mercado de EE. UU. esta abierto.
  2. Descarga velas de 1 hora y descarta la que aun no ha cerrado.
  3. Calcula la senal con strategy.py (la misma que el backtest).
  4. Solo decide UNA vez por vela nueva (no repite decisiones).
  5. Compra / vende en Alpaca paper, confirma si la orden se ejecuto y avisa.

Protecciones:
  - SOLO funciona con la URL paper de Alpaca. Si no es paper, se niega a operar.
  - Maximo de operaciones por dia (por defecto 4).
  - Stop-loss con el precio REAL de entrada que informa Alpaca.
  - No opera con ordenes pendientes.
  - Las claves se leen de variables de entorno (Secrets de GitHub), nunca del codigo.

Uso:
    python intraday_trader.py --dry-run     # calcula y muestra, NO envia ordenes
    python intraday_trader.py               # opera en paper
    python intraday_trader.py --test-trade  # compra $100 y la vende enseguida (prueba)

Variables de entorno:
    ALPACA_API_KEY, ALPACA_SECRET_KEY       obligatorias
    ALPACA_SYMBOL        (SPY)
    TIMEFRAME            (1h)  o 15m
    FAST (20) SLOW (50) BAND (0.001) STOP_LOSS (0.02)
    MAX_TRADES_PER_DAY (4)    POSITION_FRACTION (0.95)
    DRY_RUN              true para no enviar ordenes
    USD_COP_RATE         (opcional) pesos por dolar, ej. 4000; si no, se lee de Yahoo Finance
    TEST_TRADE           true = operacion de prueba (compra y vende TEST_AMOUNT, 100 USD)
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import strategy

try:  # avisos por Telegram (opcional)
    import notify
except Exception:
    notify = None

ET = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
DATA_DIR = HERE / "datos"
STATE_FILE = DATA_DIR / "intradia_state.json"
TRADES_FILE = DATA_DIR / "intradia_trades.csv"
PORTFOLIO_FILE = DATA_DIR / "intradia_portfolio.csv"
PANEL_FILE = HERE / "panel_intradia.html"

BAR_LENGTH = {"1h": timedelta(hours=1), "15m": timedelta(minutes=15)}


# ---------------------------------------------------------------------------
# Configuracion
# ---------------------------------------------------------------------------
def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def env_int(name: str, default: int) -> int:
    return int(env_float(name, default))


CFG = {
    "symbol": (os.environ.get("ALPACA_SYMBOL", "").strip() or "SPY").upper(),
    "timeframe": os.environ.get("TIMEFRAME", "").strip() or "1h",
    "fast": env_int("FAST", 20),
    "slow": env_int("SLOW", 50),
    "band": env_float("BAND", 0.001),
    "stop": env_float("STOP_LOSS", 0.02),
    "max_trades": env_int("MAX_TRADES_PER_DAY", 4),
    "fraction": env_float("POSITION_FRACTION", 0.95),
}


# ---------------------------------------------------------------------------
# Cliente minimo de Alpaca
# ---------------------------------------------------------------------------
def base_url() -> str:
    return os.environ.get("ALPACA_BASE_URL", "").strip().rstrip("/") or "https://paper-api.alpaca.markets"


def assert_paper() -> None:
    """Seguro anti-desastres: solo se opera contra la API de PAPER."""
    url = base_url()
    if url != "https://paper-api.alpaca.markets":
        raise SystemExit(
            f"BLOQUEADO: la URL de Alpaca es {url}. Este bot solo opera en "
            "https://paper-api.alpaca.markets (dinero ficticio)."
        )


def headers() -> dict:
    return {
        "APCA-API-KEY-ID": os.environ.get("ALPACA_API_KEY", "").strip(),
        "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET_KEY", "").strip(),
    }


def api(method: str, path: str, **kwargs):
    resp = requests.request(method, base_url() + path, headers=headers(), timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"Alpaca {method} {path} -> {resp.status_code}: {resp.text[:300]}")
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return resp.text


def get_position(symbol: str):
    try:
        return api("GET", f"/v2/positions/{symbol}")
    except RuntimeError as exc:
        if " 404" in str(exc):
            return None
        raise


def wait_fill(order_id: str, tries: int = 10, pause: float = 2.0) -> dict:
    """Espera unos segundos a que la orden se ejecute y devuelve su estado final."""
    order = {}
    for _ in range(tries):
        order = api("GET", f"/v2/orders/{order_id}") or {}
        if order.get("status") in ("filled", "canceled", "expired", "rejected"):
            break
        time.sleep(pause)
    return order


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------
def download_bars(symbol: str, tf: str) -> pd.DataFrame:
    import yfinance as yf

    last_err = None
    for attempt in range(1, 5):
        try:
            df = yf.download(symbol, period="60d", interval=tf, auto_adjust=True, progress=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                return df[["Open", "Close"]].dropna()
            last_err = "respuesta vacia"
        except Exception as exc:
            last_err = exc
        print(f"Intento {attempt}/4 fallido ({last_err}). Reintento...")
        time.sleep(6 * attempt)
    raise SystemExit(f"No se pudieron descargar datos de {symbol}: {last_err}")


def drop_open_bar(df: pd.DataFrame, tf: str, now_utc: datetime) -> pd.DataFrame:
    """Quita la ultima vela si todavia no ha terminado (aun se esta formando)."""
    if df.empty:
        return df
    idx = df.index
    idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    ends = idx + BAR_LENGTH[tf]
    keep = ends <= pd.Timestamp(now_utc)
    return df[keep]


# ---------------------------------------------------------------------------
# Estado y registros
# ---------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"last_bar": None, "blocked": False, "starting_cash": None,
            "trades_day": None, "trades_today": 0}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def append_csv(path: Path, row: dict) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    pd.DataFrame([row]).to_csv(path, mode="a", header=not path.exists(), index=False)


# ---------------------------------------------------------------------------
# Panel visual
# ---------------------------------------------------------------------------
def money(v: float) -> str:
    s = f"{v:,.2f}"
    return "$" + s.replace(",", "_").replace(".", ",").replace("_", ".")


def cop(v: float) -> str:
    """Formato en pesos colombianos, sin decimales: $412.000.000 COP"""
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v):,.0f}".replace(",", ".") + " COP"


@lru_cache(maxsize=1)
def get_usd_cop():
    """Pesos por dolar. Devuelve (tasa, origen) o (None, None) si no hay tasa fiable.
    1) Si defines USD_COP_RATE (variable de GitHub), se usa esa (ej. 4000 o 4000.5).
    2) Si no, se intenta leer de Yahoo Finance (COP=X). Si falla, no se muestran pesos."""
    raw = os.environ.get("USD_COP_RATE", "").strip().replace(" ", "")
    rate, src = None, None
    if raw:
        try:
            rate, src = float(raw), "tasa manual"
        except ValueError:
            print(f"USD_COP_RATE no es un numero valido ({raw}); la ignoro.")
    if rate is None:
        try:
            import yfinance as yf

            d = yf.download("COP=X", period="5d", interval="1d", progress=False)
            if d is not None and not d.empty:
                if isinstance(d.columns, pd.MultiIndex):
                    d.columns = d.columns.get_level_values(0)
                rate, src = float(d["Close"].dropna().iloc[-1]), "Yahoo Finance"
        except Exception as exc:
            print(f"No pude obtener la tasa USD/COP automaticamente: {exc}")
    if rate is None or not (500 <= rate <= 20000):   # control de cordura
        if rate is not None:
            print(f"Tasa USD/COP fuera de rango ({rate}); no muestro pesos.")
        return None, None
    return rate, src


def cop_note(value_usd: float, start_usd) -> str:
    """Texto corto en pesos para Telegram (vacio si no hay tasa)."""
    rate, src = get_usd_cop()
    if not rate:
        return ""
    line = f"\nCartera en pesos: {cop(value_usd * rate)}"
    if start_usd:
        diff = (value_usd - start_usd) * rate
        line += f" ({'+' if diff >= 0 else '-'}{cop(abs(diff))} desde el inicio)"
    return line + f"\n1 USD = {rate:,.0f} COP ({src})".replace(",", ".")


def sparkline(values: list, w: int = 640, h: int = 150, pad: int = 12) -> str:
    if len(values) < 2:
        return '<p class="m">Aun no hay suficientes datos para el grafico.</p>'
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    n = len(values)
    pts = " ".join(
        f"{pad + (w - 2 * pad) * i / (n - 1):.1f},{h - pad - (h - 2 * pad) * (v - lo) / span:.1f}"
        for i, v in enumerate(values)
    )
    color = "#22c55e" if values[-1] >= values[0] else "#ef4444"
    return (f'<svg viewBox="0 0 {w} {h}" style="width:100%"><polyline points="{pts}" fill="none" '
            f'stroke="{color}" stroke-width="2.5" stroke-linejoin="round"/></svg>')


def write_panel(state: dict, equity: float, price: float, qty: float, signal: dict, note: str) -> None:
    start = state.get("starting_cash") or equity
    rent = (equity / start - 1.0) if start else 0.0
    hist = pd.read_csv(PORTFOLIO_FILE) if PORTFOLIO_FILE.exists() else pd.DataFrame()
    vals = hist["equity"].astype(float).tolist()[-200:] if "equity" in hist.columns else []
    rows = ""
    if TRADES_FILE.exists():
        tr = pd.read_csv(TRADES_FILE).tail(8).iloc[::-1]
        for _, r in tr.iterrows():
            rows += (f"<tr><td>{escape(str(r.get('hora', '')))}</td><td>{escape(str(r.get('accion', '')))}</td>"
                     f"<td>{escape(str(r.get('estado', '')))}</td>"
                     f"<td style='text-align:right'>{escape(str(r.get('precio', '')))}</td></tr>")
    table = (f"<table><tr><th>Hora (UTC)</th><th>Accion</th><th>Estado</th><th>Precio</th></tr>{rows}</table>"
             if rows else '<p class="m">Todavia no hay operaciones.</p>')
    color = "#22c55e" if rent >= 0 else "#ef4444"
    rate, rate_src = get_usd_cop()
    cop_line = ""
    if rate:
        diff = (equity - start) * rate
        cop_line = (f'<div style="font-size:18px;font-weight:600;margin-top:4px">{escape(cop(equity * rate))}</div>'
                    f'<div style="color:{color};font-weight:600">{"+" if diff >= 0 else "-"}{escape(cop(abs(diff)))} desde el inicio</div>'
                    f'<div class="m">1 USD = {escape(f"{rate:,.0f}".replace(",", "."))} COP ({escape(rate_src)})</div>')
    html = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bot intradia {escape(CFG['symbol'])}</title>
<style>body{{margin:0;background:#0b1220;color:#e6edf7;font-family:-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:720px;margin:0 auto;padding:16px}}.c{{background:#151f33;border:1px solid #24324a;border-radius:16px;padding:16px;margin-bottom:12px}}
.k{{color:#8ba0bd;font-size:12px;text-transform:uppercase;margin-bottom:6px}}.v{{font-size:30px;font-weight:700}}
.m{{color:#8ba0bd;font-size:13px}}table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{text-align:left;padding:6px;border-bottom:1px solid #24324a}}</style></head>
<body><main><h2 style="margin:4px 0">Bot intradia {escape(CFG['symbol'])}</h2>
<p class="m">EMA {CFG['fast']}/{CFG['slow']} - velas de {escape(CFG['timeframe'])} - paper trading (dinero ficticio)</p>
<div class="c"><div class="k">Patrimonio</div><div class="v">{money(equity)}</div>
<div style="color:{color};font-weight:600">{rent * 100:+.2f}% desde el inicio</div>{cop_line}</div>
<div class="c"><div class="k">Estado</div><div>{'INVERTIDO' if qty > 0 else 'EN EFECTIVO'} ({qty:.4f} acciones) - precio {money(price)}</div>
<p class="m">Senal actual: {'COMPRA' if signal['position'] else 'FUERA'} | {escape(note)}</p></div>
<div class="c"><div class="k">Evolucion</div>{sparkline(vals)}</div>
<div class="c"><div class="k">Ultimas operaciones</div>{table}</div>
<p class="m">Actualizado: {escape(datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))}. Paper trading. No es asesoramiento financiero.</p>
</main></body></html>"""
    PANEL_FILE.write_text(html, encoding="utf-8")



def test_trade(symbol: str) -> int:
    """Operacion de PRUEBA: compra una cantidad pequena y la vende enseguida (solo paper).
    Sirve para ver el flujo completo con Alpaca. NO usa la estrategia ni toca su estado."""
    amount = env_float("TEST_AMOUNT", 100.0)
    amount = max(1.0, min(amount, 1000.0))   # tope de seguridad: 1.000 USD

    position = get_position(symbol)
    if position and float(position["qty"]) > 0:
        print(f"Ya tienes una posicion abierta en {symbol}. No hago la prueba para no interferir.")
        return 1
    pending = [o for o in (api("GET", "/v2/orders", params={"status": "open", "limit": 100}) or [])
               if o.get("symbol") == symbol]
    if pending:
        print("Hay ordenes pendientes. No hago la prueba ahora.")
        return 1

    print(f"\n>>> OPERACION DE PRUEBA: compro {money(amount)} de {symbol} y la vendo enseguida (paper)")
    buy = api("POST", "/v2/orders", json={
        "symbol": symbol, "notional": f"{amount:.2f}", "side": "buy",
        "type": "market", "time_in_force": "day"})
    b = wait_fill(buy["id"])
    b_status = b.get("status", "desconocido")
    b_price = float(b.get("filled_avg_price") or 0.0)
    b_qty = float(b.get("filled_qty") or 0.0)
    print(f"COMPRA {b_status}: {b_qty:.6f} acciones a {b_price:.2f}")
    append_csv(TRADES_FILE, {
        "hora": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "accion": "PRUEBA COMPRA", "estado": b_status, "precio": round(b_price, 4),
        "acciones": round(b_qty, 6), "vela": "prueba"})
    if b_status != "filled":
        print("La compra no se ejecuto (mercado cerrado o rechazada). Cancelo y termino.")
        try:
            api("DELETE", f"/v2/orders/{buy['id']}")
        except RuntimeError as exc:
            print(f"(no pude cancelar: {exc})")
        return 1

    time.sleep(2)
    sell = api("DELETE", f"/v2/positions/{symbol}")
    s_ord = wait_fill(sell["id"])
    s_status = s_ord.get("status", "desconocido")
    s_price = float(s_ord.get("filled_avg_price") or 0.0)
    s_qty = float(s_ord.get("filled_qty") or 0.0)
    print(f"VENTA  {s_status}: {s_qty:.6f} acciones a {s_price:.2f}")
    append_csv(TRADES_FILE, {
        "hora": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "accion": "PRUEBA VENTA", "estado": s_status, "precio": round(s_price, 4),
        "acciones": round(s_qty, 6), "vela": "prueba"})

    pnl = (s_price - b_price) * s_qty if s_status == "filled" else 0.0
    rate_t, _ = get_usd_cop()
    cop_txt = f" = {'+' if pnl >= 0 else '-'}{cop(abs(pnl) * rate_t)}" if rate_t else ""
    print(f"Resultado de la prueba: {'+' if pnl >= 0 else '-'}{money(abs(pnl))}{cop_txt} (dinero ficticio)")
    if notify is not None:
        notify.send_telegram(
            f"Prueba de operacion (paper) {symbol}\n\n"
            f"Compra: {b_qty:.4f} a {money(b_price)}\nVenta: {s_qty:.4f} a {money(s_price)}\n"
            f"Resultado: {'+' if pnl >= 0 else '-'}{money(abs(pnl))}"
            + (f" ({'+' if pnl >= 0 else '-'}{cop(abs(pnl) * get_usd_cop()[0])})" if get_usd_cop()[0] else "")
            + "\n\nDinero ficticio.")
    return 0 if s_status == "filled" else 1


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main() -> int:
    dry = "--dry-run" in sys.argv or os.environ.get("DRY_RUN", "").strip().lower() == "true"
    symbol, tf = CFG["symbol"], CFG["timeframe"]

    if tf not in BAR_LENGTH:
        raise SystemExit("TIMEFRAME debe ser 1h o 15m.")
    if CFG["fast"] >= CFG["slow"]:
        raise SystemExit("FAST debe ser menor que SLOW.")
    assert_paper()
    if not headers()["APCA-API-KEY-ID"] or not headers()["APCA-API-SECRET-KEY"]:
        raise SystemExit("Faltan ALPACA_API_KEY y/o ALPACA_SECRET_KEY.")

    print(f"Bot intradia {symbol} | velas {tf} | EMA {CFG['fast']}/{CFG['slow']} | "
          f"{'SIMULACRO (no envia ordenes)' if dry else 'PAPER'}")

    clock = api("GET", "/v2/clock")
    if not clock.get("is_open"):
        print(f"Mercado cerrado. Proxima apertura: {clock.get('next_open')}. Nada que hacer.")
        return 0

    if "--test-trade" in sys.argv or os.environ.get("TEST_TRADE", "").strip().lower() == "true":
        return test_trade(symbol)

    # 1) Datos y senal (solo velas ya cerradas)
    now_utc = datetime.now(timezone.utc)
    df = drop_open_bar(download_bars(symbol, tf), tf, now_utc)
    if len(df) < CFG["slow"] * 2:
        raise SystemExit(f"Datos insuficientes ({len(df)} velas).")
    sig = strategy.compute(df["Close"], CFG["fast"], CFG["slow"], CFG["band"], CFG["stop"])
    last_ts = df.index[-1]
    last_bar = pd.Timestamp(last_ts).tz_convert("UTC").isoformat() if last_ts.tzinfo else str(last_ts)
    price = float(df["Close"].iloc[-1])
    target = int(sig["position"].iloc[-1])
    trend = int(sig["trend"].iloc[-1])
    print(f"Ultima vela cerrada: {last_bar} | cierre {price:.2f} | "
          f"EMA rapida {sig['ema_fast'].iloc[-1]:.2f} / lenta {sig['ema_slow'].iloc[-1]:.2f} | "
          f"senal {'DENTRO' if target else 'FUERA'}")

    state = load_state()
    if not dry and state.get("last_bar") == last_bar:
        print("Esta vela ya se proceso. Espero a la siguiente.")
        return 0

    # 2) Cuenta, posicion y ordenes pendientes
    account = api("GET", "/v2/account")
    equity = float(account.get("equity", 0.0))
    cash = float(account.get("cash", 0.0))
    buying_power = float(account.get("buying_power", cash))
    position = get_position(symbol)
    qty = float(position["qty"]) if position else 0.0
    pending = [o for o in (api("GET", "/v2/orders", params={"status": "open", "limit": 100}) or [])
               if o.get("symbol") == symbol]
    if pending:
        print(f"Hay {len(pending)} orden(es) pendiente(s). No hago nada ahora; reviso en la proxima vela.")
        return 0

    if state.get("starting_cash") is None:
        state["starting_cash"] = equity

    # 3) Stop-loss con el precio REAL de entrada, y bloqueo posterior
    if state.get("blocked") and trend == 0:
        state["blocked"] = False
    if qty > 0 and CFG["stop"]:
        try:
            plpc = float(position.get("unrealized_plpc") or 0.0)
        except (TypeError, ValueError):
            plpc = 0.0
        if plpc <= -CFG["stop"]:
            print(f"STOP-LOSS: la posicion va {plpc * 100:.2f}% (limite -{CFG['stop'] * 100:.1f}%).")
            target = 0
            state["blocked"] = True
    if state.get("blocked"):
        target = 0

    # 4) Limite de operaciones por dia
    today = datetime.now(ET).date().isoformat()
    if state.get("trades_day") != today:
        state["trades_day"], state["trades_today"] = today, 0

    action, note, order = "ninguna", "sin cambios", None
    want_buy = target == 1 and qty == 0
    want_sell = target == 0 and qty > 0

    if (want_buy or want_sell) and state["trades_today"] >= CFG["max_trades"]:
        action, note = "ninguna", f"limite de {CFG['max_trades']} operaciones hoy alcanzado"
        print(note)
        want_buy = want_sell = False

    if want_buy:
        amount = round(min(cash, buying_power) * CFG["fraction"], 2)
        if amount < 1.0:
            note = "efectivo insuficiente"
        else:
            action = "COMPRA"
            note = f"comprar por {money(amount)}"
            if not dry:
                order = api("POST", "/v2/orders", json={
                    "symbol": symbol, "notional": f"{amount:.2f}", "side": "buy",
                    "type": "market", "time_in_force": "day"})
    elif want_sell:
        action = "VENTA"
        note = f"vender {qty:.6f} acciones (cerrar posicion)"
        if not dry:
            order = api("DELETE", f"/v2/positions/{symbol}")

    print(f"Accion: {action} - {note}")
    if dry:
        print("(simulacro: no se envio ninguna orden ni se guardo nada)")
        return 0

    # 5) Confirmar ejecucion y registrar lo REAL
    fill_price, filled_qty, status = price, 0.0, "sin orden"
    if order and order.get("id"):
        final = wait_fill(order["id"])
        status = final.get("status", "desconocido")
        try:
            fill_price = float(final.get("filled_avg_price") or price)
            filled_qty = float(final.get("filled_qty") or 0.0)
        except (TypeError, ValueError):
            pass
        state["trades_today"] += 1
        append_csv(TRADES_FILE, {
            "hora": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "accion": action, "estado": status, "precio": round(fill_price, 4),
            "acciones": round(filled_qty, 6), "vela": last_bar,
        })
        print(f"Orden {status}: {filled_qty:.6f} acciones a {fill_price:.2f}")

    account = api("GET", "/v2/account")
    position = get_position(symbol)
    qty_now = float(position["qty"]) if position else 0.0
    equity_now = float(account.get("equity", equity))

    state["last_bar"] = last_bar
    save_state(state)
    append_csv(PORTFOLIO_FILE, {
        "vela": last_bar, "precio": round(price, 4), "senal": "DENTRO" if target else "FUERA",
        "acciones": round(qty_now, 6), "equity": round(equity_now, 2),
    })
    write_panel(state, equity_now, price, qty_now, {"position": target}, note)

    if notify is not None and order is not None:
        notify.send_trade_alert(
            "Alpaca paper intradia", symbol, action, fill_price, fill_price * filled_qty,
            filled_qty, equity_now, state["starting_cash"], last_bar[:16],
            note=f"Estado de la orden: {status}" + cop_note(equity_now, state["starting_cash"]))
    rate_c, _ = get_usd_cop()
    print(f"Patrimonio: {money(equity_now)}" + (f" (~{cop(equity_now * rate_c)})" if rate_c else "")
          + f" | acciones: {qty_now:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
