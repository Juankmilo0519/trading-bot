#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PRUEBA RAPIDA (segundos, no semanas).

Revisa que la logica del bot funciona sobre una ventana corta y reciente:
compara la media de 100 dias, la de 200 y "comprar y mantener".

No cambia el bot ni opera: solo simula el pasado reciente para que veas
las compras/ventas que habria hecho, sus resultados y su estado actual.

Uso:
    python prueba_rapida.py
    python prueba_rapida.py --months 6
    python prueba_rapida.py --symbol QQQ
    python prueba_rapida.py --telegram      # manda el resumen a Telegram

Genera:
    prueba_rapida.html   -> pagina lista para ver en el movil
"""

import argparse
import base64
import io
from datetime import date
from pathlib import Path

import pandas as pd

import backtest as bt

try:  # aviso por Telegram (opcional)
    import notify
except Exception:
    notify = None

HERE = Path(__file__).parent
HTML_FILE = HERE / "prueba_rapida.html"

FAST = 100
SLOW = 200
COST_BPS = 5
START_CASH = 100_000.0


# ---------------------------------------------------------------------------
# Formato espanol
# ---------------------------------------------------------------------------
def es_number(value: float, decimals: int = 2) -> str:
    s = f"{value:,.{decimals}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def money(value: float) -> str:
    return "$" + es_number(value)


def pct(value: float) -> str:
    return f"{value * 100:+.2f}%".replace(".", ",")


def pct_plain(value: float) -> str:
    return f"{value * 100:.1f}%".replace(".", ",")


# ---------------------------------------------------------------------------
# Simulacion de una ventana
# ---------------------------------------------------------------------------
def simulate_window(df: pd.DataFrame, sma: int, start: str) -> dict:
    res = bt.run_backtest(df, sma, COST_BPS)
    w = res.loc[start:].copy()
    if w.empty:
        raise SystemExit("La ventana no tiene datos. Prueba con menos meses.")

    eq = w["equity"] / w["equity"].iloc[0]
    bh = w["buy_hold"] / w["buy_hold"].iloc[0]
    peak = eq.cummax()
    dd = float((eq / peak - 1.0).min())

    trades = []
    pos = w["position"]
    for i in range(1, len(pos)):
        if pos.iloc[i] != pos.iloc[i - 1]:
            trades.append({
                # la senal se lee al cierre del dia anterior
                "fecha": w.index[i - 1].date().isoformat(),
                "accion": "COMPRA" if pos.iloc[i] > pos.iloc[i - 1] else "VENTA",
                "precio": float(w["close"].iloc[i - 1]),
            })

    return {
        "sma": sma,
        "return": float(eq.iloc[-1] - 1.0),
        "dd": dd,
        "operations": len(trades),
        "exposure": float(pos.mean()),
        "trades": trades,
        "eq": eq,
        "bh": bh,
        "started_in": bool(pos.iloc[0] > 0),
        "value": START_CASH * float(eq.iloc[-1]),
    }


def current_signal(df: pd.DataFrame, sma: int) -> dict:
    close = df["Close"].astype(float)
    sma_now = float(close.rolling(sma).mean().iloc[-1])
    price = float(close.iloc[-1])
    return {
        "sma": sma,
        "price": price,
        "sma_now": sma_now,
        "invested": price > sma_now,
    }


# ---------------------------------------------------------------------------
# Grafico
# ---------------------------------------------------------------------------
def chart_base64(symbol: str, months: int, fast: dict, slow: dict) -> str:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8.2, 4.0), dpi=140)
    ax.plot(fast["eq"].index, fast["eq"] * 100, label=f"Media {fast['sma']}",
            linewidth=1.8, color="#1a73e8")
    ax.plot(slow["eq"].index, slow["eq"] * 100, label=f"Media {slow['sma']}",
            linewidth=1.8, color="#0f9d58")
    ax.plot(fast["bh"].index, fast["bh"] * 100, label="Comprar y mantener",
            linewidth=1.2, color="#94a3b8", linestyle="--")
    ax.set_title(f"{symbol} - ultimos {months} meses (base 100)", fontsize=11)
    ax.set_ylabel("Capital (base 100)", fontsize=9)
    ax.tick_params(labelsize=8)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, loc="best")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
CSS = """
:root{--bg:#f7f8fb;--card:#fff;--ink:#15202b;--mut:#5b6b7c;--line:#e3e8ef;--green:#0f9d58;--red:#d93025;--blue:#1a73e8;--amber:#b26a00}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;line-height:1.5}
main{max-width:760px;margin:0 auto;padding:22px 16px 48px}
h1{font-size:24px;margin:0 0 4px;letter-spacing:-.02em}
.sub{color:var(--mut);margin:0 0 18px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px}
.card .k{font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.card .v{font-size:22px;font-weight:800;margin:4px 0 2px}
.card .h{font-size:12px;color:var(--mut)}
.up{color:var(--green)}.down{color:var(--red)}.flat{color:var(--mut)}
.section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:14px 0}
.section h2{font-size:15px;margin:0 0 10px}
.badges{display:flex;flex-wrap:wrap;gap:10px;margin-top:6px}
.badge{display:inline-block;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:700}
.badge.in{background:rgba(15,157,88,.12);color:var(--green)}
.badge.cash{background:rgba(245,158,11,.14);color:var(--amber)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 5px;border-bottom:1px solid var(--line)}
th{color:var(--mut);font-weight:600}
td.r,th.r{text-align:right}
.muted{color:var(--mut);font-size:13px}
img{width:100%;height:auto;border-radius:10px;border:1px solid var(--line);background:#fff}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.note{background:#fffaf0;border-left:4px solid var(--amber);border-radius:8px;padding:12px 14px;font-size:13px}
footer{margin-top:26px;color:var(--mut);font-size:12px;border-top:1px solid var(--line);padding-top:12px}
@media(max-width:520px){.grid{grid-template-columns:1fr}.cols{grid-template-columns:1fr}h1{font-size:21px}}
@media print{body{background:#fff}.section,.card{break-inside:avoid}}
"""


def trades_table(result: dict) -> str:
    if not result["trades"]:
        return ('<p class="muted">Sin operaciones en esta ventana. '
                "La senal no cambio.</p>")
    rows = []
    for t in result["trades"]:
        cls = "up" if t["accion"] == "COMPRA" else "down"
        rows.append(
            f"<tr><td>{t['fecha']}</td><td class='{cls}'>{t['accion']}</td>"
            f"<td class='r'>{money(t['precio'])}</td></tr>"
        )
    head = ("<table><thead><tr><th>Fecha senal</th><th>Accion</th>"
            "<th class='r'>Precio</th></tr></thead><tbody>" + "".join(rows) +
            "</tbody></table>")
    if result["started_in"]:
        head += '<p class="muted">Ya venia invertido al inicio de la ventana.</p>'
    return head


def signal_badge(sig: dict) -> str:
    if sig["invested"]:
        return (f'<span class="badge in">Media {sig["sma"]}: INVERTIDO</span>')
    return f'<span class="badge cash">Media {sig["sma"]}: EN EFECTIVO</span>'


def build_html(symbol: str, months: int, start: str, end: str,
               fast: dict, slow: dict, chart: str,
               fast_sig: dict, slow_sig: dict) -> str:
    def card(label, res, value):
        cls = "up" if res["return"] > 0 else ("down" if res["return"] < 0 else "flat")
        return (
            f'<div class="card"><div class="k">{label}</div>'
            f'<div class="v {cls}">{pct(res["return"])}</div>'
            f'<div class="h">peor caida {pct_plain(res["dd"])} · '
            f'{res["operations"]} ops</div>'
            f'<div class="h">cartera {money(value)}</div></div>'
        )

    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Prueba rapida - {symbol}</title>
<style>{CSS}</style></head>
<body><main>
<h1>Prueba rapida del bot</h1>
<p class="sub">{symbol} · ultimos {months} meses · {start} a {end} · generada el {date.today().isoformat()}</p>

<div class="grid">
  {card(f"Media {fast['sma']}", fast, fast["value"])}
  {card(f"Media {slow['sma']}", slow, slow["value"])}
  {card("Comprar y mantener", {"return": float(fast["bh"].iloc[-1] - 1.0),
                               "dd": float((fast["bh"] / fast["bh"].cummax() - 1).min()),
                               "operations": 0},
        START_CASH * float(fast["bh"].iloc[-1]))}
</div>

<div class="section">
  <h2>Ahora mismo</h2>
  <p style="margin:0 0 6px">Precio de cierre: <strong>{money(fast_sig['price'])}</strong>
     · media {fast['sma']}: {money(fast_sig['sma_now'])}
     · media {slow['sma']}: {money(slow_sig['sma_now'])}</p>
  <div class="badges">{signal_badge(fast_sig)}{signal_badge(slow_sig)}</div>
</div>

<div class="section">
  <h2>Evolucion (base 100)</h2>
  <img src="data:image/png;base64,{chart}" alt="Evolucion de las tres estrategias">
</div>

<div class="cols">
  <div class="section">
    <h2>Operaciones · media {fast['sma']}</h2>
    {trades_table(fast)}
  </div>
  <div class="section">
    <h2>Operaciones · media {slow['sma']}</h2>
    {trades_table(slow)}
  </div>
</div>

<div class="note">
  <strong>Ojo:</strong> una ventana corta es ruido. Esto sirve para comprobar que la
  logica, el panel y los avisos funcionan; <strong>no</strong> para elegir la "mejor"
  media. El pasado no garantiza el futuro.
</div>

<footer>Prueba educativa con dinero ficticio. No es asesoramiento financiero.</footer>
</main></body></html>"""


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Prueba rapida del bot (ventana corta).")
    parser.add_argument("--symbol", default="SPY")
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--fast", type=int, default=FAST)
    parser.add_argument("--slow", type=int, default=SLOW)
    parser.add_argument("--telegram", action="store_true",
                        help="Enviar el resumen a Telegram")
    args = parser.parse_args()

    symbol = args.symbol.upper()
    months = max(1, args.months)

    hist_start = (pd.Timestamp.today().normalize() - pd.DateOffset(years=4)).date().isoformat()
    print(f"\nDescargando {symbol} (desde {hist_start}) ...")
    df = bt.download(symbol, hist_start)
    end_ts = df.index[-1]
    start_ts = end_ts - pd.DateOffset(months=months)
    start = start_ts.date().isoformat()
    end = end_ts.date().isoformat()
    print(f"Ventana: {start} a {end} ({months} meses)")

    fast = simulate_window(df, args.fast, start_ts)
    slow = simulate_window(df, args.slow, start_ts)

    fast_sig = current_signal(df, args.fast)
    slow_sig = current_signal(df, args.slow)

    print("\n===== PRUEBA RAPIDA =====")
    for label, r in ((f"Media {fast['sma']}", fast), (f"Media {slow['sma']}", slow)):
        print(f"{label:12s}: {pct(r['return']):>8s} | peor caida {pct_plain(r['dd']):>6s}"
              f" | {r['operations']:2d} operaciones | cartera {money(r['value'])}")
        for t in r["trades"]:
            print(f"    {t['fecha']}  {t['accion']:6s}  {money(t['precio'])}")
    print(f"Comprar y mantener: {pct(float(fast['bh'].iloc[-1] - 1))}")
    print(f"\nAhora: precio {money(fast_sig['price'])} | "
          f"media {fast['sma']} -> {'INVERTIDO' if fast_sig['invested'] else 'EFECTIVO'} | "
          f"media {slow['sma']} -> {'INVERTIDO' if slow_sig['invested'] else 'EFECTIVO'}")

    print("\nGenerando grafico y pagina ...")
    chart = chart_base64(symbol, months, fast, slow)
    HTML_FILE.write_text(
        build_html(symbol, months, start, end, fast, slow, chart, fast_sig, slow_sig),
        encoding="utf-8",
    )
    print(f"Pagina lista: {HTML_FILE.name}")

    if args.telegram:
        if notify is None:
            print("No hay notify.py; no se envio el aviso.")
            return
        text = (
            f"🧪 Prueba rapida · {symbol} · {months} meses\n\n"
            f"Media {fast['sma']}: {pct(fast['return'])} "
            f"(peor caida {pct_plain(fast['dd'])}, {fast['operations']} ops)\n"
            f"Media {slow['sma']}: {pct(slow['return'])} "
            f"(peor caida {pct_plain(slow['dd'])}, {slow['operations']} ops)\n"
            f"Comprar y mantener: {pct(float(fast['bh'].iloc[-1] - 1))}\n\n"
            f"Ahora: media {fast['sma']} "
            f"{'INVERTIDO' if fast_sig['invested'] else 'EFECTIVO'}, "
            f"media {slow['sma']} "
            f"{'INVERTIDO' if slow_sig['invested'] else 'EFECTIVO'}.\n\n"
            "Detalle: prueba_rapida.html"
        )
        if notify.send_telegram(text):
            print("Resumen enviado a Telegram.")
        else:
            print("No se pudo enviar a Telegram (revisa las claves).")


if __name__ == "__main__":
    main()
