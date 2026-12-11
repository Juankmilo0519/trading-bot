#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backtest de una estrategia MUY simple de seguimiento de tendencia.

Regla:
  - Si el precio de cierre de hoy esta POR ENCIMA de su media movil de 200 dias
    -> estas invertido (compras y te quedas).
  - Si esta POR DEBAJO -> estas fuera, en efectivo.

Es una de las estrategias mas estudiadas que existen (trend following).
NO es una maquina de hacer dinero: solo sirve para ver si la idea tiene sentido
antes de arriesgar dinero real.

Uso:
    python backtest.py
    python backtest.py --ticker QQQ
    python backtest.py --ticker SPY --start 2010-01-01

Salidas:
    resultados_<TICKER>.csv   -> curva de capital dia a dia
    grafico_<TICKER>.png      -> grafico comparando con comprar y mantener
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

# --- Configuracion (puedes cambiarla aqui) ---------------------------------
TICKER = "SPY"          # ETF o accion, por ejemplo: SPY, QQQ, VOO, AAPL
SMA_WINDOW = 200        # dias de la media movil
START = "2005-01-01"    # desde cuando descargar datos
COST_BPS = 5            # coste por operacion en puntos basicos (5 = 0.05%)
TRADING_DAYS = 252
# ---------------------------------------------------------------------------


def download(ticker: str, start: str) -> pd.DataFrame:
    """Descarga precios ajustados (dividendos incluidos) desde Yahoo Finance."""
    import yfinance as yf

    df = yf.download(ticker, start=start, auto_adjust=True, progress=False)
    if df is None or df.empty:
        raise SystemExit(f"No se pudieron descargar datos para {ticker}.")

    # yfinance a veces devuelve columnas de dos niveles; las aplanamos.
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    return df


def run_backtest(df: pd.DataFrame, sma_window: int, cost_bps: float) -> pd.DataFrame:
    """Devuelve un DataFrame con la curva de capital y la posicion dia a dia."""
    close = df["Close"].astype(float)

    sma = close.rolling(sma_window).mean()
    # 1 = queremos estar invertidos, 0 = en efectivo
    signal = (close > sma).astype(float)
    # Aplicamos la senal del dia ANTERIOR para no "ver el futuro".
    position = signal.shift(1).fillna(0.0)

    daily_return = close.pct_change().fillna(0.0)
    strat_return = position * daily_return

    # Coste solo cuando cambia la posicion (comprar o vender).
    trades = position.diff().abs().fillna(0.0)
    strat_return = strat_return - trades * (cost_bps / 10_000.0)

    out = pd.DataFrame(
        {
            "close": close,
            "sma": sma,
            "signal": signal,
            "position": position,
            "daily_return": daily_return,
            "strat_return": strat_return,
        }
    )
    out["equity"] = (1.0 + out["strat_return"]).cumprod()
    out["buy_hold"] = (1.0 + out["daily_return"]).cumprod()
    out["trade"] = trades
    return out


def max_drawdown(equity: pd.Series) -> float:
    peak = equity.cummax()
    dd = equity / peak - 1.0
    return float(dd.min())


def cagr(equity: pd.Series, periods: int) -> float:
    if periods <= 0 or equity.iloc[-1] <= 0:
        return float("nan")
    years = periods / TRADING_DAYS
    return float(equity.iloc[-1] ** (1.0 / years) - 1.0)


def sharpe(returns: pd.Series) -> float:
    r = returns.iloc[1:]  # el primer dia no cuenta
    std = r.std()
    if std == 0 or np.isnan(std):
        return float("nan")
    return float(r.mean() / std * np.sqrt(TRADING_DAYS))


def summarize(res: pd.DataFrame, label: str, equity_col: str,
              exposure: float, operations: int) -> dict:
    eq = res[equity_col]
    ret = eq.pct_change().fillna(0.0)
    return {
        "Estrategia": label,
        "Retorno total": eq.iloc[-1] - 1.0,
        "CAGR (anual)": cagr(eq, len(eq)),
        "Volatilidad anual": float(ret.std() * np.sqrt(TRADING_DAYS)),
        "Sharpe": sharpe(ret),
        "Max drawdown": max_drawdown(eq),
        "Dias invertido": exposure,
        "Operaciones": operations,
    }


def format_pct(x: float) -> str:
    return f"{x * 100:6.2f}%"


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest de tendencia por SMA.")
    parser.add_argument("--ticker", default=TICKER, help="Simbolo, ej. SPY, QQQ")
    parser.add_argument("--start", default=START, help="Fecha inicio YYYY-MM-DD")
    parser.add_argument("--sma", type=int, default=SMA_WINDOW, help="Dias de la media movil")
    parser.add_argument("--cost-bps", type=float, default=COST_BPS, help="Coste por operacion")
    args = parser.parse_args()

    ticker = args.ticker.upper()
    print(f"\nDescargando {ticker} desde {args.start} ...")
    df = download(ticker, args.start)
    print(f"{len(df)} dias de datos ({df.index[0].date()} a {df.index[-1].date()})")

    res = run_backtest(df, args.sma, args.cost_bps)

    strat = summarize(
        res, f"{ticker} SMA{args.sma}", "equity",
        exposure=float(res["position"].mean()),
        operations=int((res["trade"] > 0).sum()),
    )
    hold = summarize(
        res, f"{ticker} comprar y mantener", "buy_hold",
        exposure=1.0, operations=0,
    )
    table = pd.DataFrame([strat, hold]).set_index("Estrategia")

    cols_pct = ["Retorno total", "CAGR (anual)", "Volatilidad anual", "Max drawdown", "Dias invertido"]
    printable = table.copy()
    for c in cols_pct:
        printable[c] = printable[c].map(format_pct)
    printable["Sharpe"] = printable["Sharpe"].map(lambda v: f"{v:6.2f}")
    printable["Operaciones"] = printable["Operaciones"].astype(int)

    print("\n===== RESULTADOS =====")
    print(printable.to_string())
    print("\nNota: 'Max drawdown' es la mayor caida desde un maximo (negativo = perdida).")
    print("      El backtest incluye costes, pero el pasado NO garantiza el futuro.\n")

    outdir = Path(__file__).parent
    res.to_csv(outdir / f"resultados_{ticker}.csv")
    print(f"Curva de capital guardada en: resultados_{ticker}.csv")

    # Grafico
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(11, 6))
        ax.plot(res.index, res["equity"], label=f"{ticker} SMA{args.sma}", linewidth=1.6)
        ax.plot(res.index, res["buy_hold"], label=f"{ticker} comprar y mantener", linewidth=1.2, alpha=0.8)
        ax.set_title(f"{ticker}: estrategia vs comprar y mantener (1 = capital inicial)")
        ax.set_ylabel("Capital (x veces)")
        ax.grid(alpha=0.3)
        ax.legend()
        fig.tight_layout()
        png = outdir / f"grafico_{ticker}.png"
        fig.savefig(png, dpi=130)
        print(f"Grafico guardado en: {png.name}")
    except Exception as exc:  # el grafico es opcional
        print(f"(No se pudo crear el grafico: {exc})")


if __name__ == "__main__":
    main()
