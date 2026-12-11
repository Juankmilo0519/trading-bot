#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Paper trading: simula el bot con dinero FICTICIO. No toca dinero real.

Cada vez que lo ejecutas:
  1. Descarga el ultimo precio de cierre.
  2. Mira si esta por encima o por debajo de su media movil de 200 dias.
  3. Compra / vende en la simulacion si la senal ha cambiado.
  4. Guarda el estado y genera un panel visual (index.html) facil de leer.

Uso:
    python paper_trader.py
    python paper_trader.py --ticker QQQ --cash 5000

Archivos que crea/actualiza:
    paper_state.json      -> tu cartera simulada (efectivo + acciones)
    paper_trades.csv      -> registro de cada operacion simulada
    paper_portfolio.csv   -> valor de la cartera cada dia
    index.html            -> PANEL VISUAL para abrir en el navegador
"""

import argparse
import json
import os
from html import escape
from pathlib import Path
from string import Template

import pandas as pd

try:  # avisos por Telegram (opcional)
    import notify
except Exception:  # si falta notify.py, el bot sigue funcionando
    notify = None

# --- Configuracion (puedes cambiarla aqui) ---------------------------------
TICKER = "SPY"
SMA_WINDOW = 200
STARTING_CASH = 10_000.0   # dinero ficticio inicial
COST_RATE = 0.0005         # 0.05% de coste por operacion
# ---------------------------------------------------------------------------

HERE = Path(__file__).parent
STATE_FILE = HERE / "paper_state.json"
TRADES_FILE = HERE / "paper_trades.csv"
PORTFOLIO_FILE = HERE / "paper_portfolio.csv"
DASHBOARD_FILE = HERE / "index.html"


# ---------------------------------------------------------------------------
# Utilidades de formato (numeros al estilo espanol)
# ---------------------------------------------------------------------------
def es_number(value: float, decimals: int = 2) -> str:
    s = f"{value:,.{decimals}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def money(value: float) -> str:
    return "$" + es_number(value)


def pct_es(value: float) -> str:
    return f"{value * 100:+.2f}%".replace(".", ",")


# ---------------------------------------------------------------------------
# Descarga de datos
# ---------------------------------------------------------------------------
def download(ticker: str) -> pd.DataFrame:
    import time

    import yfinance as yf

    last_err = None
    for attempt in range(1, 5):
        try:
            df = yf.download(ticker, period="2y", auto_adjust=True, progress=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                return df[["Close"]].dropna()
            last_err = "respuesta vacia"
        except Exception as exc:  # red, limite de peticiones, etc.
            last_err = exc
        print(f"Intento {attempt}/4 fallido ({last_err}). Reintentando en unos segundos...")
        time.sleep(8 * attempt)
    raise SystemExit(f"No se pudieron descargar datos para {ticker} tras varios intentos: {last_err}")


# ---------------------------------------------------------------------------
# Estado y registros
# ---------------------------------------------------------------------------
def load_state(ticker: str, starting_cash: float) -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        if state.get("ticker") == ticker:
            state.setdefault("starting_cash", float(starting_cash))
            return state
        print(f"Aviso: el estado guardado era de {state.get('ticker')}, empiezo de cero para {ticker}.")
    return {
        "ticker": ticker,
        "cash": float(starting_cash),
        "shares": 0.0,
        "last_signal": 0,
        "last_date": None,
        "starting_cash": float(starting_cash),
    }


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def append_trade(row: dict) -> None:
    df = pd.DataFrame([row])
    header = not TRADES_FILE.exists()
    df.to_csv(TRADES_FILE, mode="a", header=header, index=False)


def append_portfolio(row: dict) -> None:
    if PORTFOLIO_FILE.exists():
        old = pd.read_csv(PORTFOLIO_FILE)
        old = old[old["fecha"] != row["fecha"]]
    else:
        old = pd.DataFrame()
    new = pd.concat([old, pd.DataFrame([row])], ignore_index=True)
    new.to_csv(PORTFOLIO_FILE, index=False)


# ---------------------------------------------------------------------------
# Panel visual (HTML)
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
<title>Mi bot de trading - $ticker</title>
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
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}
th{color:var(--mut);font-weight:600}
td.r,th.r{text-align:right}
.muted{color:var(--mut);font-size:13px;margin:0}
footer{margin-top:8px;color:var(--mut);font-size:12px;line-height:1.5}
.warn{color:var(--warn)}
svg{width:100%;height:auto;display:block}
@media(max-width:380px){.grid{grid-template-columns:1fr}.hero .value{font-size:32px}}
</style>
</head>
<body>
<main>
  <header>
    <h1>Mi bot de trading</h1>
    <p class="sub">$ticker - media movil de $sma dias - paper trading (dinero ficticio)</p>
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
      <div class="k">Precio de cierre</div>
      <div class="v">$precio</div>
      <div class="hint">Media $sma: $sma_valor</div>
    </div>
  </div>

  <section class="card">
    <div class="k">Que hara el bot</div>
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
    <p class="warn">Paper trading con dinero ficticio. No es asesoramiento financiero.</p>
  </footer>
</main>
</body>
</html>
"""
)


def write_dashboard(state: dict, ticker: str, sma_window: int,
                    starting_cash: float, price: float, sma_now: float,
                    signal: int) -> None:
    hist = pd.read_csv(PORTFOLIO_FILE) if PORTFOLIO_FILE.exists() else pd.DataFrame()
    trades = pd.read_csv(TRADES_FILE) if TRADES_FILE.exists() else pd.DataFrame()

    value = state["cash"] + state["shares"] * price
    rent = (value / starting_cash - 1.0) if starting_cash else 0.0
    delta_class = "up" if rent > 0 else ("down" if rent < 0 else "flat")

    values = []
    if "valor_cartera" in hist.columns:
        values = hist["valor_cartera"].astype(float).tolist()[-120:]
    svg = sparkline_svg(values)

    if state["shares"] > 0:
        efectivo_texto = f"{es_number(state['shares'], 4)} acciones - efectivo {money(state['cash'])}"
        estado, badge_class = "INVERTIDO", "in"
        accion_futura = (
            f"Vendera {ticker} si cierra por debajo de {money(sma_now)}. "
            f"Si sigue por encima, mantiene la posicion."
        )
    else:
        efectivo_texto = f"Todo en efectivo ({money(state['cash'])})"
        estado, badge_class = "EN EFECTIVO", "cash"
        accion_futura = (
            f"Comprara {ticker} si cierra por encima de {money(sma_now)}. "
            f"Si sigue por debajo, se queda en efectivo."
        )

    if trades.empty:
        tabla = ('<p class="muted">Todavia no hay operaciones. '
                 "El bot comprara cuando se cumpla la senal.</p>")
    else:
        rows = []
        for _, r in trades.tail(8).iloc[::-1].iterrows():
            accion = str(r.get("accion", ""))
            cls = "up" if accion == "COMPRA" else "down"
            rows.append(
                f"<tr><td>{escape(str(r.get('fecha', '')))}</td>"
                f'<td class="{cls}">{escape(accion)}</td>'
                f"<td class='r'>{money(float(r.get('precio', 0)))}</td>"
                f"<td class='r'>{money(float(r.get('importe', 0)))}</td></tr>"
            )
        tabla = (
            "<table><thead><tr><th>Fecha</th><th>Accion</th>"
            "<th class='r'>Precio</th><th class='r'>Importe</th></tr></thead>"
            "<tbody>" + "".join(rows) + "</tbody></table>"
        )

    updated = str(hist["fecha"].iloc[-1]) if "fecha" in hist.columns and not hist.empty else "sin datos"

    html_doc = DASHBOARD_TEMPLATE.substitute(
        ticker=escape(ticker),
        sma=sma_window,
        valor=money(value),
        rentabilidad=pct_es(rent),
        delta_class=delta_class,
        badge_class=badge_class,
        estado=estado,
        efectivo_texto=escape(efectivo_texto),
        precio=money(price),
        sma_valor=money(sma_now),
        accion_futura=escape(accion_futura),
        svg=svg,
        tabla=tabla,
        updated=escape(updated),
    )
    DASHBOARD_FILE.write_text(html_doc, encoding="utf-8")


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main() -> None:
    # Si hay claves de Alpaca en el entorno, operamos en la cuenta paper real.
    if os.environ.get("ALPACA_API_KEY", "").strip() and os.environ.get("ALPACA_SECRET_KEY", "").strip():
        import alpaca_trader

        alpaca_trader.main()
        return

    parser = argparse.ArgumentParser(description="Paper trading con media movil.")
    parser.add_argument("--ticker", default=TICKER)
    parser.add_argument("--sma", type=int, default=SMA_WINDOW)
    parser.add_argument("--cash", type=float, default=STARTING_CASH)
    args = parser.parse_args()

    ticker = args.ticker.upper()
    df = download(ticker)
    close = df["Close"].astype(float)
    sma = close.rolling(args.sma).mean()

    if len(close) < args.sma + 1:
        raise SystemExit(f"Necesito al menos {args.sma + 1} dias de datos.")

    last_date = close.index[-1].date().isoformat()
    price = float(close.iloc[-1])
    sma_now = float(sma.iloc[-1])
    signal = 1 if price > sma_now else 0

    state = load_state(ticker, args.cash)
    starting_cash = float(state.get("starting_cash", args.cash))

    if state.get("last_date") == last_date:
        print(f"\nYa procese el cierre del {last_date}. Nada que hacer hoy.")
        print(f"Precio {price:.2f} | SMA{args.sma} {sma_now:.2f} | "
              f"{'INVERTIDO' if state['shares'] > 0 else 'EN EFECTIVO'}")
        write_dashboard(state, ticker, args.sma, starting_cash, price, sma_now, signal)
        print(f"Panel actualizado: {DASHBOARD_FILE.name}")
        return

    action = "nada"
    trade_amount = 0.0
    trade_shares = 0.0
    if signal == 1 and state["shares"] == 0 and state["cash"] > 0:
        invest = state["cash"] * (1 - COST_RATE)
        shares = invest / price
        cost = state["cash"] * COST_RATE
        append_trade({
            "fecha": last_date, "ticker": ticker, "accion": "COMPRA",
            "precio": round(price, 4), "acciones": round(shares, 6),
            "importe": round(state["cash"], 2), "coste": round(cost, 2),
        })
        trade_amount = state["cash"]
        trade_shares = shares
        state["shares"] = shares
        state["cash"] = 0.0
        action = "COMPRA"
    elif signal == 0 and state["shares"] > 0:
        proceeds = state["shares"] * price
        cost = proceeds * COST_RATE
        append_trade({
            "fecha": last_date, "ticker": ticker, "accion": "VENTA",
            "precio": round(price, 4), "acciones": round(state["shares"], 6),
            "importe": round(proceeds, 2), "coste": round(cost, 2),
        })
        trade_amount = proceeds
        trade_shares = state["shares"]
        state["cash"] = proceeds - cost
        state["shares"] = 0.0
        action = "VENTA"

    state["last_signal"] = signal
    state["last_date"] = last_date
    save_state(state)

    value = state["cash"] + state["shares"] * price
    append_portfolio({
        "fecha": last_date, "ticker": ticker, "precio": round(price, 4),
        "sma": round(sma_now, 4), "senal": "INVERTIDO" if signal else "EFECTIVO",
        "acciones": round(state["shares"], 6), "efectivo": round(state["cash"], 2),
        "valor_cartera": round(value, 2),
    })

    if notify is not None and action in ("COMPRA", "VENTA"):
        sent = notify.send_trade_alert(
            "Paper local", ticker, action, price, trade_amount, trade_shares,
            value, starting_cash, last_date,
        )
        if sent:
            print("Aviso de Telegram enviado.")

    print(f"\n===== PAPER TRADING {ticker} ({last_date}) =====")
    print(f"Precio cierre : {price:.2f}")
    print(f"SMA{args.sma}      : {sma_now:.2f}")
    print(f"Senal         : {'INVERTIDO (precio > media)' if signal else 'EN EFECTIVO (precio < media)'}")
    print(f"Accion hoy    : {action}")
    print(f"Acciones      : {state['shares']:.6f}")
    print(f"Efectivo      : {state['cash']:.2f}")
    print(f"Valor cartera : {value:.2f}")
    print(f"Rentabilidad  : {(value / starting_cash - 1) * 100:+.2f}% (sobre capital inicial {starting_cash:.2f})")

    write_dashboard(state, ticker, args.sma, starting_cash, price, sma_now, signal)
    print(f"\nPanel visual  : {DASHBOARD_FILE.name}")
    print(f"Historial en {PORTFOLIO_FILE.name} | operaciones en {TRADES_FILE.name}")


if __name__ == "__main__":
    main()
