#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Paper trading: simula el bot con dinero FICTICIO. No toca dinero real.

Cada vez que lo ejecutas:
  1. Descarga el ultimo precio de cierre.
  2. Mira si esta por encima o por debajo de su media movil de 200 dias.
  3. Compra / vende en la simulacion si la senal ha cambiado.
  4. Guarda el estado en paper_state.json y el historial en paper_portfolio.csv.

Uso:
    python paper_trader.py
    python paper_trader.py --ticker QQQ --cash 5000

Archivos que crea/actualiza:
    paper_state.json      -> tu cartera simulada (efectivo + acciones)
    paper_trades.csv      -> registro de cada operacion simulada
    paper_portfolio.csv   -> valor de la cartera cada dia
"""

import argparse
import json
from datetime import date
from pathlib import Path

import pandas as pd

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


def load_state(ticker: str, starting_cash: float) -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        if state.get("ticker") == ticker:
            return state
        print(f"Aviso: el estado guardado era de {state.get('ticker')}, empiezo de cero para {ticker}.")
    return {
        "ticker": ticker,
        "cash": float(starting_cash),
        "shares": 0.0,
        "last_signal": 0,
        "last_date": None,
    }


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def append_trade(row: dict) -> None:
    df = pd.DataFrame([row])
    header = not TRADES_FILE.exists()
    df.to_csv(TRADES_FILE, mode="a", header=header, index=False)


def append_portfolio(row: dict) -> None:
    # Evita duplicar el mismo dia si lo ejecutas varias veces.
    if PORTFOLIO_FILE.exists():
        old = pd.read_csv(PORTFOLIO_FILE)
        old = old[old["fecha"] != row["fecha"]]
    else:
        old = pd.DataFrame()
    new = pd.concat([old, pd.DataFrame([row])], ignore_index=True)
    new.to_csv(PORTFOLIO_FILE, index=False)


def main() -> None:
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

    if state.get("last_date") == last_date:
        print(f"\nYa procese el cierre del {last_date}. Nada que hacer hoy.")
        print(f"Precio {price:.2f} | SMA{args.sma} {sma_now:.2f} | "
              f"{'INVERTIDO' if state['shares'] > 0 else 'EN EFECTIVO'}")
        return

    action = "nada"
    if signal == 1 and state["shares"] == 0 and state["cash"] > 0:
        invest = state["cash"] * (1 - COST_RATE)
        shares = invest / price
        cost = state["cash"] * COST_RATE
        append_trade({
            "fecha": last_date, "ticker": ticker, "accion": "COMPRA",
            "precio": round(price, 4), "acciones": round(shares, 6),
            "importe": round(state["cash"], 2), "coste": round(cost, 2),
        })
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

    print(f"\n===== PAPER TRADING {ticker} ({last_date}) =====")
    print(f"Precio cierre : {price:.2f}")
    print(f"SMA{args.sma}      : {sma_now:.2f}")
    print(f"Senal         : {'INVERTIDO (precio > media)' if signal else 'EN EFECTIVO (precio < media)'}")
    print(f"Accion hoy    : {action}")
    print(f"Acciones      : {state['shares']:.6f}")
    print(f"Efectivo      : {state['cash']:.2f}")
    print(f"Valor cartera : {value:.2f}")
    start = args.cash
    print(f"Rentabilidad  : {(value / start - 1) * 100:+.2f}% (sobre capital inicial {start:.2f})")
    print(f"\nHistorial en {PORTFOLIO_FILE.name} | operaciones en {TRADES_FILE.name}")


if __name__ == "__main__":
    main()
