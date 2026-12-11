#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
REPORTE POR TELEGRAM del bot intradia (solo lectura: NO opera).

Manda una grafica (cartera + precio con EMAs) y un resumen con:
cartera, efectivo, total, hoy, en que esta invertido, cuanto compro/vendio hoy.
Una vez al dia (ultima hora de mercado) tambien manda el panel HTML.

Uso:
    python reporte_intradia.py            # envia si el mercado esta abierto
    python reporte_intradia.py --force    # envia aunque este cerrado
    python reporte_intradia.py --panel    # adjunta ademas el panel HTML
    python reporte_intradia.py --no-send  # solo muestra el texto y guarda PNG
"""

import argparse
import io
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import intraday_trader as bot
import strategy

CO = ZoneInfo("America/Bogota")
ET = bot.ET


# ---------------------------------------------------------------------------
# Formato
# ---------------------------------------------------------------------------
def es_number(v: float, d: int = 2) -> str:
    s = f"{v:,.{d}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def money(v: float) -> str:
    return "$" + es_number(v)


def smoney(v: float) -> str:
    return ("+" if v >= 0 else "-") + money(abs(v))


def spct(v: float) -> str:
    return f"{v * 100:+.2f}%".replace(".", ",")


def fnum(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
def tg_post(method: str, data: dict, files=None) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return False
    base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
    data = dict(data, chat_id=chat)
    try:
        r = requests.post(f"{base}/bot{token}/{method}", data=data, files=files, timeout=60)
        if r.status_code >= 400:
            print(f"Telegram {method} error {r.status_code}: {r.text[:200]}")
            return False
        return True
    except Exception as exc:
        print(f"Telegram {method} no disponible: {exc}")
        return False


# ---------------------------------------------------------------------------
# Datos de Alpaca (paper)
# ---------------------------------------------------------------------------
def equity_history(starting_hint):
    """Historial de cartera: primero Alpaca, si no el CSV del bot."""
    try:
        h = bot.api("GET", "/v2/account/portfolio/history",
                    params={"period": "1M", "timeframe": "1H", "extended_hours": "false"})
        ts, eq = h.get("timestamp") or [], h.get("equity") or []
        rows = [(pd.Timestamp(t, unit="s", tz="UTC").tz_convert(CO), float(e))
                for t, e in zip(ts, eq) if e is not None]
        if len(rows) >= 2:
            df = pd.DataFrame(rows, columns=["t", "equity"])
            return df, fnum(h.get("base_value"), None) or starting_hint, False
    except Exception as exc:
        print(f"(historial de Alpaca no disponible: {exc})")
    try:
        d = pd.read_csv(bot.PORTFOLIO_FILE)
        d["t"] = pd.to_datetime(d["vela"], utc=True, errors="coerce").dt.tz_convert(CO)
        d = d.dropna(subset=["t"])[["t", "equity"]].astype({"equity": float})
        return d, starting_hint, True   # el CSV del bot ya viene en escala simulada
    except Exception:
        return pd.DataFrame(columns=["t", "equity"]), starting_hint, False


def todays_fills(symbol: str):
    start_et = datetime.now(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    after = start_et.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        orders = bot.api("GET", "/v2/orders", params={
            "status": "closed", "after": after, "direction": "asc", "limit": 100}) or []
    except Exception as exc:
        print(f"(no pude leer las ordenes de hoy: {exc})")
        return []
    fills = []
    for o in orders:
        qty = fnum(o.get("filled_qty"))
        if o.get("symbol") != symbol or qty <= 0:
            continue
        price = fnum(o.get("filled_avg_price"))
        when = pd.Timestamp(o.get("filled_at") or o.get("submitted_at")).tz_convert(CO)
        fills.append({"side": o.get("side"), "qty": qty, "price": price,
                      "amount": qty * price, "when": when})
    return fills


def price_and_signal(symbol: str):
    """Velas cerradas + EMAs, con la misma funcion que usa el bot."""
    try:
        df = bot.drop_open_bar(bot.download_bars(symbol, bot.CFG["timeframe"]),
                               bot.CFG["timeframe"], datetime.now(timezone.utc))
        if len(df) < bot.CFG["slow"] * 2:
            return None, None
        sig = strategy.compute(df["Close"], bot.CFG["fast"], bot.CFG["slow"],
                               bot.CFG["band"], bot.CFG["stop"])
        return df, sig
    except (SystemExit, Exception) as exc:
        print(f"(sin precios para la grafica: {exc})")
        return None, None


# ---------------------------------------------------------------------------
# Grafica
# ---------------------------------------------------------------------------
def build_chart(symbol, hist, start_cash, df, sig) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    bg, card = "#0b1220", "#151f33"
    txt, mut, grid = "#e6edf7", "#8ba0bd", "#24324a"
    up, blue, amber = "#22c55e", "#60a5fa", "#f59e0b"

    fig = plt.figure(figsize=(8.0, 5.8), dpi=150, constrained_layout=True)
    fig.patch.set_facecolor(bg)
    ax1, ax2 = fig.subplots(2, 1, gridspec_kw={"height_ratios": [1.15, 1.0]})
    for ax in (ax1, ax2):
        ax.set_facecolor(bg)
        ax.tick_params(colors=mut, labelsize=8)
        for sp in ax.spines.values():
            sp.set_color(grid)
        ax.grid(color=grid, alpha=0.55, linewidth=0.6)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"${x:,.0f}"))

    # --- cartera ---
    vals = hist["equity"].astype(float)
    color = up if (len(vals) and vals.iloc[-1] >= start_cash) else "#ef4444"
    if len(hist) >= 2:
        x = range(len(hist))
        ax1.plot(x, vals.values, color=color, linewidth=2.0, label="Cartera")
        ax1.fill_between(x, vals.values, start_cash, color=color, alpha=0.10)
        ax1.axhline(start_cash, color=mut, linestyle="--", linewidth=1.0, label="Capital inicial")
        step = max(len(hist) // 5, 1)
        ticks = list(range(0, len(hist), step))
        ax1.set_xticks(ticks)
        ax1.set_xticklabels([hist["t"].iloc[i].strftime("%d %b") for i in ticks])
        ax1.legend(loc="upper left", fontsize=8, facecolor=card, edgecolor=grid, labelcolor=txt)
        lo, hi = min(vals.min(), start_cash), max(vals.max(), start_cash)
    else:
        v = float(vals.iloc[-1]) if len(vals) else start_cash
        ax1.bar(["Inicio", "Ahora"], [start_cash, v], color=[mut, up], width=0.5)
        lo, hi = min(start_cash, v), max(start_cash, v)
    pad = max((hi - lo) * 0.15, abs(hi) * 0.003, 1.0)
    ax1.set_ylim(lo - pad, hi + pad)
    ax1.set_title(f"{symbol} · Alpaca paper", color=txt, fontsize=12, loc="left", pad=9)
    ax1.set_ylabel("Cartera", color=mut, fontsize=8)

    # --- precio y EMAs ---
    if df is not None and sig is not None:
        n = min(len(df), 150)
        c = df["Close"].astype(float).iloc[-n:]
        x = range(n)
        ax2.plot(x, c.values, color=blue, linewidth=1.5, label="Precio")
        ax2.plot(x, sig["ema_fast"].iloc[-n:].values, color=amber, linewidth=1.2,
                 label=f"EMA {bot.CFG['fast']}")
        ax2.plot(x, sig["ema_slow"].iloc[-n:].values, color="#c084fc", linewidth=1.2,
                 label=f"EMA {bot.CFG['slow']}")
        step = max(n // 5, 1)
        ticks = list(range(0, n, step))
        ax2.set_xticks(ticks)
        ax2.set_xticklabels([c.index[i].strftime("%d %b") for i in ticks])
        ax2.legend(loc="upper left", fontsize=8, facecolor=card, edgecolor=grid, labelcolor=txt)
        ax2.set_title(f"{symbol} · precio y medias (velas de {bot.CFG['timeframe']})",
                      color=txt, fontsize=9, loc="left")
    else:
        ax2.text(0.5, 0.5, "Sin historial de precio", ha="center", va="center",
                 color=mut, transform=ax2.transAxes)
        ax2.set_xticks([])

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=bg, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------
def build_caption(symbol, account, position, start_cash, fills, sig, state) -> str:
    real_eq = fnum(account.get("equity"))
    last_real = fnum(account.get("last_equity"))
    vc = state.get("virtual_capital")
    real_start = fnum(state.get("starting_cash"), real_eq)
    qty = fnum(position.get("qty")) if position else 0.0
    mv = fnum(position.get("market_value")) if position else 0.0
    if vc:   # capital simulado (ej. 100.000 COP): cartera = capital + ganancia real del bot
        equity = vc + (real_eq - real_start)
        last_eq = vc + (last_real - real_start) if last_real > 0 else 0.0
        start_cash = vc
        cash = max(equity - mv, 0.0)
    else:
        equity, last_eq = real_eq, last_real
        cash = fnum(account.get("cash"))
    total = equity - start_cash
    total_pct = total / start_cash if start_cash else 0.0
    day = equity - last_eq if last_eq > 0 else 0.0
    day_pct = day / last_eq if last_eq > 0 else 0.0

    now_co = datetime.now(CO)
    L = [f"📊 {symbol} · Alpaca paper",
         f"📅 {now_co:%Y-%m-%d} · {now_co:%I:%M %p} (Colombia)", "",
         f"💼 Cartera: {money(equity)}",
         f"💵 Efectivo: {money(cash)}",
         f"📈 Total: {smoney(total)} ({spct(total_pct)})",
         f"📉 Hoy: {smoney(day)} ({spct(day_pct)})"]
    rate, _src = bot.get_usd_cop()
    if rate:
        L.append(f"🇨🇴 En pesos: {bot.cop(equity * rate)} "
                 f"(total {'+' if total >= 0 else '-'}{bot.cop(abs(total) * rate)}, "
                 f"hoy {'+' if day >= 0 else '-'}{bot.cop(abs(day) * rate)})")

    L += ["", f"Estado: {'INVERTIDO' if qty > 0 else 'EN EFECTIVO'}"]
    if sig is not None:
        ef, es = float(sig["ema_fast"].iloc[-1]), float(sig["ema_slow"].iloc[-1])
        L.append(f"Señal: EMA {bot.CFG['fast']} {money(ef)} {'>' if ef > es else '<'} "
                 f"EMA {bot.CFG['slow']} {money(es)}")

    if position and qty > 0:
        share = mv / equity if equity else 0.0
        L += ["", f"📌 Invertido en: {symbol} (ETF del S&P 500)",
              f"{es_number(qty, 4)} acciones = {money(mv)} ({share * 100:.0f}% de la cartera)",
              f"Entrada: {money(fnum(position.get('avg_entry_price')))} · "
              f"P&L abierto: {smoney(fnum(position.get('unrealized_pl')))} "
              f"({spct(fnum(position.get('unrealized_plpc')))})"]

    buys = [f for f in fills if f["side"] == "buy"]
    sells = [f for f in fills if f["side"] == "sell"]
    L += ["", f"🛒 Compró hoy: {money(sum(f['amount'] for f in buys))} ({len(buys)})",
          f"💰 Vendió hoy: {money(sum(f['amount'] for f in sells))} ({len(sells)})"]
    for f in fills[-4:]:
        e = "🟢" if f["side"] == "buy" else "🔴"
        L.append(f"{e} {f['when']:%I:%M %p} {'Compra' if f['side'] == 'buy' else 'Venta'} "
                 f"{es_number(f['qty'], 4)} a {money(f['price'])}")
    max_t = bot.CFG["max_trades"]
    L.append(f"🔁 Operaciones hoy: {state.get('trades_today', len(fills))} de {max_t}")
    L += ["", "Paper trading (dinero ficticio)."]
    return "\n".join(L)[:1000]


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--panel", action="store_true")
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    force = args.force or os.environ.get("REPORT_FORCE", "").strip().lower() == "true"

    bot.assert_paper()
    if not bot.headers()["APCA-API-KEY-ID"] or not bot.headers()["APCA-API-SECRET-KEY"]:
        raise SystemExit("Faltan ALPACA_API_KEY y/o ALPACA_SECRET_KEY.")

    if not force and not bot.api("GET", "/v2/clock").get("is_open"):
        print("Mercado cerrado: no envio reporte (usa --force para forzarlo).")
        return 0

    symbol = bot.CFG["symbol"]
    state = bot.load_state()
    account = bot.api("GET", "/v2/account")
    position = bot.get_position(symbol)
    equity = fnum(account.get("equity"))
    hist, base, hist_is_virtual = equity_history(state.get("starting_cash"))
    start_cash = fnum(state.get("starting_cash") or base or equity, equity)
    vc = state.get("virtual_capital")
    if vc:                        # grafica en la escala del capital simulado
        if len(hist) and not hist_is_virtual:
            hist = hist.assign(equity=hist["equity"].astype(float) - start_cash + vc)
        start_cash = vc

    fills = todays_fills(symbol)
    df, sig = price_and_signal(symbol)
    png = build_chart(symbol, hist, start_cash, df, sig)
    caption = build_caption(symbol, account, position, start_cash, fills, sig, state)

    print(caption)
    if args.out:
        Path(args.out).write_bytes(png)
    if args.no_send:
        return 0

    if not tg_post("sendPhoto", {"caption": caption}, {"photo": ("grafica.png", png, "image/png")}):
        print("No se pudo enviar la grafica; envio solo el texto.")
        tg_post("sendMessage", {"text": caption})

    send_panel = args.panel or force or datetime.now(ET).hour == 15
    if send_panel and bot.PANEL_FILE.exists():
        name = f"panel_{symbol}_{datetime.now(CO):%Y-%m-%d}.html"
        tg_post("sendDocument", {"caption": "📄 Panel completo · ábrelo con Chrome"},
                {"document": (name, bot.PANEL_FILE.read_bytes(), "text/html")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
