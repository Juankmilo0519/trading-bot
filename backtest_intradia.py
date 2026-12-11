#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BACKTEST INTRADIA (1 hora y 15 minutos).

Simula en segundos lo que el bot habria hecho en el pasado reciente, con la
MISMA estrategia que el bot en vivo (strategy.py), incluyendo costes y
deslizamiento (slippage).

Modelo de ejecucion (realista, sin "ver el futuro"):
  - La senal se calcula con el CIERRE de una barra.
  - La orden se ejecuta en la APERTURA de la barra siguiente.
    (si entre medias hay una noche, el hueco del precio cuenta)

Uso:
    python backtest_intradia.py                       # SPY, 1h y 15m
    python backtest_intradia.py --ticker QQQ
    python backtest_intradia.py --timeframe 1h --fast 20 --slow 50
    python backtest_intradia.py --demo                # datos inventados (prueba tecnica)

Salida (carpeta resultados/):
    backtest_<TICKER>_<tf>.md   informe legible en el movil
    backtest_<TICKER>_<tf>.png  grafico estrategia vs comprar y mantener
"""

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

import strategy

try:  # aviso por Telegram (opcional)
    import notify
except Exception:
    notify = None

HERE = Path(__file__).parent
OUTDIR = HERE / "resultados"

# yfinance limita el historial intradia: 1h ~2 anos, 15m ~60 dias.
TIMEFRAMES = {
    "1h": {"interval": "1h", "period": "730d", "label": "1 hora"},
    "15m": {"interval": "15m", "period": "60d", "label": "15 minutos"},
}


# ---------------------------------------------------------------------------
# Formato espanol
# ---------------------------------------------------------------------------
def pct(x: float, signed: bool = False) -> str:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "n/d"
    s = f"{x * 100:+.2f}%" if signed else f"{x * 100:.2f}%"
    return s.replace(".", ",")


def num(x: float, d: int = 2) -> str:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "n/d"
    return f"{x:.{d}f}".replace(".", ",")


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------
def download(ticker: str, tf: str) -> pd.DataFrame:
    import yfinance as yf

    cfg = TIMEFRAMES[tf]
    last_err = None
    for attempt in range(1, 5):
        try:
            df = yf.download(ticker, period=cfg["period"], interval=cfg["interval"],
                             auto_adjust=True, progress=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
                return df
            last_err = "respuesta vacia"
        except Exception as exc:
            last_err = exc
        print(f"Intento {attempt}/4 fallido ({last_err}). Reintento...")
        time.sleep(6 * attempt)
    raise SystemExit(f"No se pudieron descargar datos de {ticker} ({tf}): {last_err}")


def demo_data(tf: str, seed: int = 7) -> pd.DataFrame:
    """Datos INVENTADOS (paseo aleatorio) solo para probar que el codigo corre."""
    rng = np.random.default_rng(seed)
    days = 400 if tf == "1h" else 60
    step = 60 if tf == "1h" else 15
    per_day = int(390 / step) + (1 if tf == "1h" else 0)
    sessions = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=days)
    idx = []
    for d in sessions:
        start = pd.Timestamp(d).tz_localize("America/New_York") + pd.Timedelta(hours=9, minutes=30)
        idx += [start + pd.Timedelta(minutes=step * k) for k in range(per_day)]
    idx = pd.DatetimeIndex(idx)
    n = len(idx)
    vol = 0.0012 if tf == "1h" else 0.0006
    rets = rng.normal(0.00002, vol, n)
    close = 400 * np.cumprod(1 + rets)
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, vol / 3, n))
    return pd.DataFrame({"Open": open_, "High": close, "Low": close,
                         "Close": close, "Volume": 1_000_000}, index=idx)


# ---------------------------------------------------------------------------
# Simulacion
# ---------------------------------------------------------------------------
def run_backtest(df: pd.DataFrame, fast: int, slow: int, band: float, stop: float,
                 cost_bps: float, slip_bps: float) -> dict:
    sig = strategy.compute(df["Close"], fast, slow, band, stop)
    pos = sig["position"].values                  # decidida al cierre de la barra i
    o = df["Open"].values.astype(float)
    c = df["Close"].values.astype(float)

    prev = np.r_[0.0, pos[:-1]]                   # lo que se tenia antes de decidir
    pp, pn = prev[:-1], pos[:-1]
    c0, c1, o1 = c[:-1], c[1:], o[1:]

    stay = (pp == 1) & (pn == 1)
    enter = (pp == 0) & (pn == 1)
    leave = (pp == 1) & (pn == 0)

    gross = np.zeros(len(c1))
    gross[stay] = c1[stay] / c0[stay] - 1.0       # sigue dentro (incluye hueco nocturno)
    gross[enter] = c1[enter] / o1[enter] - 1.0    # entra en la apertura
    gross[leave] = o1[leave] / c0[leave] - 1.0    # sale en la apertura

    change = np.abs(pn - pp)
    net = gross - change * (cost_bps + slip_bps) / 10_000.0
    bh = c1 / c0 - 1.0

    # Operaciones completas (entrada -> salida)
    trades, g, active = [], 1.0, False
    for k in range(len(net)):
        if enter[k]:
            active, g = True, 1.0
        if active:
            g *= 1.0 + net[k]
        if leave[k] and active:
            trades.append(g - 1.0)
            active = False
    open_trade = g - 1.0 if active else None

    idx = df.index[1:]
    return {
        "idx": idx,
        "net": pd.Series(net, index=idx),
        "bh": pd.Series(bh, index=idx),
        "invested": float(np.mean(pn)) if len(pn) else 0.0,
        "orders": int(change.sum()),
        "trades": trades,
        "open_trade": open_trade,
    }


def metrics(r: pd.Series, ann: float) -> dict:
    eq = (1.0 + r).cumprod()
    peak = eq.cummax()
    dd = float((eq / peak - 1.0).min()) if len(eq) else float("nan")
    std = r.std()
    sharpe = float(r.mean() / std * np.sqrt(ann)) if std and not np.isnan(std) else float("nan")
    return {
        "total": float(eq.iloc[-1] - 1.0) if len(eq) else float("nan"),
        "mdd": dd,
        "sharpe": sharpe,
    }


# ---------------------------------------------------------------------------
# Informe
# ---------------------------------------------------------------------------
def build_report(ticker: str, tf: str, params: dict, res: dict, demo: bool) -> tuple[str, dict]:
    net, bh, idx = res["net"], res["bh"], res["idx"]
    years = max((idx[-1] - idx[0]).total_seconds() / (365.25 * 86400), 1e-9)
    ann = len(net) / years
    days = (idx[-1] - idx[0]).days

    m_s = metrics(net, ann)
    m_b = metrics(bh, ann)
    half = len(net) // 2
    m1 = metrics(net.iloc[:half], ann)
    m2 = metrics(net.iloc[half:], ann)
    b1 = metrics(bh.iloc[:half], ann)
    b2 = metrics(bh.iloc[half:], ann)

    trades = res["trades"]
    n_tr = len(trades)
    wins = [t for t in trades if t > 0]
    win_rate = len(wins) / n_tr if n_tr else float("nan")
    avg_win = float(np.mean(wins)) if wins else float("nan")
    losses = [t for t in trades if t <= 0]
    avg_loss = float(np.mean(losses)) if losses else float("nan")

    checks = [
        ("Gana a comprar y mantener (retorno total)", m_s["total"] > m_b["total"]),
        ("Tiene menor caida maxima que comprar y mantener", m_s["mdd"] > m_b["mdd"]),
        ("Mejor Sharpe que comprar y mantener", (not np.isnan(m_s["sharpe"])) and m_s["sharpe"] > m_b["sharpe"]),
        ("Muestra suficiente (30 o mas operaciones)", n_tr >= 30),
        ("Positiva en las DOS mitades del periodo", m1["total"] > 0 and m2["total"] > 0),
    ]
    passed = sum(1 for _, ok in checks if ok)

    L = []
    L.append(f"# Backtest {ticker} - barras de {TIMEFRAMES[tf]['label']}")
    if demo:
        L.append("\n> DATOS INVENTADOS (modo demo). Solo sirve para probar que el codigo funciona.")
    L.append(f"\nPeriodo: {idx[0].date()} a {idx[-1].date()} ({days} dias, {len(net)} barras)")
    L.append(f"Estrategia: EMA {params['fast']}/{params['slow']}, banda {pct(params['band'])}, "
             f"stop-loss {pct(params['stop'])}")
    L.append(f"Costes: {num(params['cost_bps'], 1)} bps + slippage {num(params['slip_bps'], 1)} bps por orden")
    L.append("\n## Resultado\n")
    L.append("| | Estrategia | Comprar y mantener |")
    L.append("|---|---:|---:|")
    L.append(f"| Retorno total | {pct(m_s['total'], True)} | {pct(m_b['total'], True)} |")
    L.append(f"| Peor caida | {pct(m_s['mdd'])} | {pct(m_b['mdd'])} |")
    L.append(f"| Sharpe | {num(m_s['sharpe'])} | {num(m_b['sharpe'])} |")
    L.append(f"| Tiempo invertido | {pct(res['invested'])} | 100,00% |")
    L.append("\n## Operaciones\n")
    L.append(f"- Operaciones completas: {n_tr}" +
             (f" (+1 abierta: {pct(res['open_trade'], True)})" if res["open_trade"] is not None else ""))
    L.append(f"- Ordenes enviadas: {res['orders']}")
    L.append(f"- Porcentaje ganador: {pct(win_rate)}")
    L.append(f"- Ganancia media: {pct(avg_win, True)} | Perdida media: {pct(avg_loss, True)}")
    L.append("\n## Consistencia (periodo partido en dos mitades)\n")
    L.append("| | Estrategia | Comprar y mantener |")
    L.append("|---|---:|---:|")
    L.append(f"| Primera mitad | {pct(m1['total'], True)} | {pct(b1['total'], True)} |")
    L.append(f"| Segunda mitad | {pct(m2['total'], True)} | {pct(b2['total'], True)} |")
    L.append(f"\n## Pruebas superadas: {passed} de {len(checks)}\n")
    for text, ok in checks:
        L.append(f"- {'OK' if ok else 'NO'} - {text}")
    L.append("\n## Como leerlo\n")
    L.append("- Superar las pruebas NO garantiza ganancias futuras. Suspender casi todas es una "
             "senal clara de que esta version no sirve tal cual.")
    L.append(f"- Con solo {days} dias de datos el resultado es ruidoso, sobre todo en 15 minutos "
             "(el historial gratuito es de ~60 dias).")
    L.append("- No incluye impuestos, ni diferencias entre el precio simulado y el real, ni la regla PDT.")
    L.append("- No cambies los parametros hasta que salga bonito: eso es sobreajuste y en vivo falla.")
    L.append("\nNo es asesoramiento financiero.")
    summary = {"passed": passed, "total_checks": len(checks), "ret": m_s["total"],
               "bh": m_b["total"], "mdd": m_s["mdd"], "trades": n_tr}
    return "\n".join(L) + "\n", summary


def save_chart(path: Path, ticker: str, tf: str, res: dict) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        eq = (1.0 + res["net"]).cumprod()
        bh = (1.0 + res["bh"]).cumprod()
        fig, ax = plt.subplots(figsize=(10, 5))
        ax.plot(range(len(eq)), eq.values, label="Estrategia", linewidth=1.6)
        ax.plot(range(len(bh)), bh.values, label="Comprar y mantener", linewidth=1.2, alpha=0.8)
        ax.set_title(f"{ticker} - barras de {TIMEFRAMES[tf]['label']} (1 = capital inicial)")
        ax.set_xlabel("Barras")
        ax.grid(alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(path, dpi=120)
        plt.close(fig)
    except Exception as exc:
        print(f"(No se pudo crear el grafico: {exc})")


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Backtest intradia EMA (1h / 15m).")
    ap.add_argument("--ticker", default="SPY")
    ap.add_argument("--timeframe", choices=["1h", "15m", "both"], default="both")
    ap.add_argument("--fast", type=int, default=20)
    ap.add_argument("--slow", type=int, default=50)
    ap.add_argument("--band", type=float, default=0.001, help="0.001 = 0,1%%")
    ap.add_argument("--stop", type=float, default=0.02, help="0.02 = 2%%; 0 = sin stop")
    ap.add_argument("--cost-bps", type=float, default=1.0, help="comision/spread por orden")
    ap.add_argument("--slippage-bps", type=float, default=2.0, help="deslizamiento por orden")
    ap.add_argument("--demo", action="store_true", help="usa datos inventados (prueba tecnica)")
    ap.add_argument("--telegram", action="store_true", help="envia el resumen a Telegram")
    args = ap.parse_args()

    if args.fast >= args.slow:
        raise SystemExit("--fast debe ser menor que --slow.")

    ticker = args.ticker.upper()
    OUTDIR.mkdir(exist_ok=True)
    tfs = ["1h", "15m"] if args.timeframe == "both" else [args.timeframe]
    params = {"fast": args.fast, "slow": args.slow, "band": args.band, "stop": args.stop,
              "cost_bps": args.cost_bps, "slip_bps": args.slippage_bps}

    tg_lines = []
    for tf in tfs:
        print(f"\n=== {ticker} - {TIMEFRAMES[tf]['label']} ===")
        df = demo_data(tf) if args.demo else download(ticker, tf)
        if len(df) < args.slow * 3:
            print(f"Pocos datos ({len(df)} barras). Salto {tf}.")
            continue
        print(f"{len(df)} barras ({df.index[0]} a {df.index[-1]})")

        res = run_backtest(df, args.fast, args.slow, args.band, args.stop,
                           args.cost_bps, args.slippage_bps)
        text, s = build_report(ticker, tf, params, res, args.demo)
        suffix = "_demo" if args.demo else ""
        (OUTDIR / f"backtest_{ticker}_{tf}{suffix}.md").write_text(text, encoding="utf-8")
        save_chart(OUTDIR / f"backtest_{ticker}_{tf}{suffix}.png", ticker, tf, res)
        print(text)
        tg_lines.append(
            f"{TIMEFRAMES[tf]['label']}: {pct(s['ret'], True)} vs mantener {pct(s['bh'], True)} | "
            f"caida {pct(s['mdd'])} | {s['trades']} operaciones | pruebas {s['passed']}/{s['total_checks']}"
        )

    if args.telegram and notify is not None and tg_lines:
        suffix = "_demo" if args.demo else ""
        for tf in tfs:
            line = next((x for x in tg_lines if x.startswith(TIMEFRAMES[tf]["label"])), None)
            if not line:
                continue
            p = line.split(" | ")
            cap = (f"📊 Backtest {ticker}" + (" (DEMO)" if args.demo else "") + "\n\n"
                   f"⏱ {p[0]}\n📉 {p[1]}\n🔁 {p[2]}\n✅ {p[3]}\n\n"
                   "⚠️ Resultado pasado, no garantiza nada. Dinero ficticio.")
            png = OUTDIR / f"backtest_{ticker}_{tf}{suffix}.png"
            ok = notify.send_photo(png, cap) if png.exists() else notify.send_telegram(cap)
            print("Telegram:", "enviado" if ok else "no enviado")
    return 0


if __name__ == "__main__":
    sys.exit(main())
