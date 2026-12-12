#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
REPORTE DIARIO POR TELEGRAM (solo lectura, no opera).

Lee el estado que deja el bot (Alpaca paper o paper local), genera:
  1. una grafica PNG de la cartera y del precio,
  2. un resumen de ganancias / perdidas,
  3. el archivo index.html del panel,

y lo manda todo por Telegram.

No coloca ordenes ni modifica la cartera. Se puede ejecutar cuando quieras.

Uso:
    python reporte.py                 # envia a Telegram
    python reporte.py --no-send       # solo muestra y guarda la grafica
    python reporte.py --out grafica.png
"""

import argparse
import io
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

HERE = Path(__file__).parent
CO = ZoneInfo("America/Bogota")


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


def now_co() -> datetime:
    """Hora de Colombia. FORCE_NOW sirve para probar el formato."""
    forced = os.environ.get("FORCE_NOW", "").strip()
    if forced:
        dt = datetime.fromisoformat(forced)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CO)
        return dt.astimezone(CO)
    return datetime.now(CO)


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


def _post(method: str, data: dict, files: dict | None = None) -> bool:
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
    return _post("sendMessage", {"chat_id": chat, "text": text,
                                  "disable_web_page_preview": True})


def send_photo(png: bytes, caption: str) -> bool:
    _, chat, _ = telegram_config()
    if not chat:
        return False
    return _post(
        "sendPhoto",
        {"chat_id": chat, "caption": caption[:1024]},
        {"photo": ("grafica.png", png, "image/png")},
    )


def send_document(content: bytes, filename: str, caption: str) -> bool:
    _, chat, _ = telegram_config()
    if not chat:
        return False
    return _post(
        "sendDocument",
        {"chat_id": chat, "caption": caption[:1024]},
        {"document": (filename, content, "text/html")},
    )


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------
def find_files() -> dict:
    """Busca el estado de Alpaca; si no existe, usa el paper local."""
    candidates = [
        ("Alpaca paper", HERE / "alpaca_state.json",
         HERE / "alpaca_portfolio.csv", HERE / "alpaca_trades.csv"),
        ("Paper local", HERE / "paper_state.json",
         HERE / "paper_portfolio.csv", HERE / "paper_trades.csv"),
    ]
    for broker, state, portfolio, trades in candidates:
        if state.exists() and portfolio.exists():
            return {
                "broker": broker,
                "state": state,
                "portfolio": portfolio,
                "trades": trades,
                "html": HERE / "index.html",
            }
    raise SystemExit(
        "No encuentro alpaca_state.json / paper_state.json. "
        "Ejecuta antes el bot (o espera a que corra solo)."
    )


def load_data(files: dict) -> tuple:
    with open(files["state"], "r", encoding="utf-8") as f:
        state = json.load(f)

    try:
        hist = pd.read_csv(files["portfolio"])
    except pd.errors.EmptyDataError:
        raise SystemExit("El historial de cartera esta vacio todavia.")
    hist["fecha"] = pd.to_datetime(hist["fecha"], errors="coerce")
    hist = hist.dropna(subset=["fecha"]).sort_values("fecha")
    hist = hist.drop_duplicates("fecha", keep="last").reset_index(drop=True)
    if hist.empty or "valor_cartera" not in hist.columns:
        raise SystemExit("El historial de cartera no tiene datos validos.")

    trades = None
    if files["trades"].exists():
        try:
            trades = pd.read_csv(files["trades"])
            if "fecha" in trades.columns:
                trades["fecha"] = pd.to_datetime(trades["fecha"], errors="coerce")
        except pd.errors.EmptyDataError:
            trades = None

    return state, hist, trades


def alpaca_snapshot(symbol: str):
    """Datos exactos de la cuenta paper, si hay claves. Si no, None."""
    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        return None
    base = os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    try:
        acc = requests.get(f"{base}/v2/account", headers=headers, timeout=20)
        if acc.status_code >= 400:
            print(f"(Alpaca account {acc.status_code}; uso el CSV)")
            return None
        account = acc.json()
        pos = requests.get(f"{base}/v2/positions/{symbol}", headers=headers, timeout=20)
        position = pos.json() if pos.status_code == 200 else None
        return {"account": account, "position": position}
    except Exception as exc:
        print(f"(sin datos de Alpaca: {exc}); uso el CSV")
        return None


def compute_metrics(state: dict, hist: pd.DataFrame, trades, snap=None) -> dict:
    last = hist.iloc[-1]
    value = float(last["valor_cartera"])
    cash = float(state.get("cash", 0.0) or 0.0)
    starting_cash = float(state.get("starting_cash") or 100_000.0)
    total_pl = value - starting_cash
    total_pct = total_pl / starting_cash if starting_cash else 0.0

    if len(hist) >= 2:
        prev = float(hist["valor_cartera"].iloc[-2])
        daily_pl = value - prev
        daily_pct = daily_pl / prev if prev else 0.0
    else:
        daily_pl, daily_pct = 0.0, 0.0

    shares = float(state.get("shares", 0.0) or 0.0)
    price = float(last.get("precio", 0.0) or 0.0)
    sma_now = float(last.get("sma", 0.0) or 0.0)
    invested = str(last.get("senal", "")).upper() == "INVERTIDO"
    last_date = last["fecha"].date().isoformat()

    avg_entry = None
    unrealized = None
    if shares > 0 and trades is not None and not trades.empty:
        buys = trades[trades["accion"].astype(str).str.upper().str.startswith("COMPRA")]
        if not buys.empty:
            b = buys.iloc[-1]
            qty = float(b.get("acciones", 0.0) or 0.0)
            amount = float(b.get("importe", 0.0) or 0.0)
            if qty > 0:
                avg_entry = amount / qty
                unrealized = shares * price - amount

    buys_today = sells_today = 0.0
    buy_count = sell_count = ops_today = 0
    if trades is not None and not trades.empty and "fecha" in trades.columns:
        today = trades[trades["fecha"] == last["fecha"]]
        for _, row in today.iterrows():
            action = str(row.get("accion", "")).upper()
            amount = float(row.get("importe", 0.0) or 0.0)
            if action.startswith("COMPRA"):
                buys_today += amount
                buy_count += 1
            elif action.startswith("VENTA"):
                sells_today += amount
                sell_count += 1
        ops_today = buy_count + sell_count

    # Si hay claves de Alpaca, usa la cuenta real de paper para el saldo y el P&L.
    if snap and snap.get("account"):
        acc = snap["account"]
        pos = snap.get("position")
        value = float(acc.get("equity", value) or value)
        cash = float(acc.get("cash", cash) or cash)
        last_equity = float(acc.get("last_equity", 0.0) or 0.0)
        if last_equity > 0:
            daily_pl = value - last_equity
            daily_pct = daily_pl / last_equity
        if pos:
            shares = float(pos.get("qty", shares) or 0.0)
            if pos.get("current_price"):
                price = float(pos["current_price"])
            if pos.get("avg_entry_price"):
                avg_entry = float(pos["avg_entry_price"])
            if "unrealized_pl" in pos:
                unrealized = float(pos.get("unrealized_pl") or 0.0)
        else:
            shares, avg_entry, unrealized = 0.0, None, None
        invested = shares > 0
        total_pl = value - starting_cash
        total_pct = total_pl / starting_cash if starting_cash else 0.0

    return {
        "last_date": last_date,
        "value": value,
        "cash": cash,
        "starting_cash": starting_cash,
        "total_pl": total_pl,
        "total_pct": total_pct,
        "daily_pl": daily_pl,
        "daily_pct": daily_pct,
        "shares": shares,
        "price": price,
        "sma_now": sma_now,
        "invested": invested,
        "avg_entry": avg_entry,
        "unrealized": unrealized,
        "buys_today": buys_today,
        "sells_today": sells_today,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "ops_today": ops_today,
    }


# ---------------------------------------------------------------------------
# Grafica
# ---------------------------------------------------------------------------
def price_history(symbol: str):
    """Precio y media de 200 dias (para el panel inferior)."""
    try:
        import yfinance as yf

        df = yf.download(symbol, period="1y", auto_adjust=True, progress=False)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        close = df["Close"].astype(float)
        sma = close.rolling(200).mean()
        return pd.DataFrame({"close": close, "sma": sma}).dropna(subset=["close"])
    except Exception as exc:
        print(f"(sin precio para la grafica: {exc})")
        return None


def build_chart(symbol: str, broker: str, hist: pd.DataFrame,
                starting_cash: float, price_df) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    bg, card = "#0b1220", "#151f33"
    txt, mut, grid = "#e6edf7", "#8ba0bd", "#24324a"
    up, down, blue, amber = "#22c55e", "#ef4444", "#60a5fa", "#f59e0b"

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

    # --- cartera ---
    vals = hist["valor_cartera"].astype(float)
    if len(hist) >= 2:
        ax1.plot(hist["fecha"], vals, color=up, linewidth=2.2, label="Cartera")
        ax1.fill_between(hist["fecha"], vals, starting_cash,
                         color=up, alpha=0.10)
        ax1.axhline(starting_cash, color=mut, linestyle="--",
                    linewidth=1.0, label="Capital inicial")
        ax1.legend(loc="upper left", fontsize=8, facecolor=card,
                   edgecolor=grid, labelcolor=txt)
    else:
        bar_vals = [starting_cash, float(vals.iloc[-1])]
        ax1.bar(["Inicio", "Hoy"], bar_vals, color=[mut, up], width=0.5)
        ax1.set_ylim(min(bar_vals) * 0.98, max(bar_vals) * 1.02)

    lo = min(float(vals.min()), starting_cash)
    hi = max(float(vals.max()), starting_cash)
    pad = max((hi - lo) * 0.15, abs(hi) * 0.003, 1.0)
    ax1.set_ylim(lo - pad, hi + pad)
    ax1.set_title(f"{symbol} · {broker}", color=txt, fontsize=12,
                  loc="left", pad=9)
    ax1.set_ylabel("Cartera", color=mut, fontsize=8)
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))

    # --- precio y media ---
    if price_df is not None and len(price_df) >= 2:
        ax2.plot(price_df.index, price_df["close"], color=blue,
                 linewidth=1.6, label="Precio")
        if "sma" in price_df.columns and price_df["sma"].notna().any():
            ax2.plot(price_df.index, price_df["sma"], color=amber,
                     linewidth=1.3, label="Media 200")
        ax2.legend(loc="upper left", fontsize=8, facecolor=card,
                   edgecolor=grid, labelcolor=txt)
        ax2.set_title(f"{symbol} · precio y media de 200 dias",
                      color=txt, fontsize=9, loc="left")
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    else:
        ax2.text(0.5, 0.5, "Sin historial de precio",
                 ha="center", va="center", color=mut,
                 transform=ax2.transAxes)
        ax2.set_xticks([])

    fig.autofmt_xdate(rotation=0, ha="center")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=bg, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Texto del mensaje
# ---------------------------------------------------------------------------
def build_caption(symbol: str, broker: str, m: dict) -> str:
    now = now_co()
    rate = usd_cop_rate()
    signal_up = (m["price"] > m["sma_now"]) if m["sma_now"] else m["invested"]
    signal_line = (
        f"Señal: precio {money(m['price'])} "
        f"{'>' if signal_up else '<'} media 200 {money(m['sma_now'])}"
        if m["sma_now"] else
        f"Señal: {'alcista' if signal_up else 'bajista'}"
    )
    lines = [
        f"📊 {symbol} · {broker}",
        f"📅 {now.strftime('%Y-%m-%d · %I:%M %p')} (Colombia)",
        "",
        f"💼 Cartera: {money(m['value'])}",
        f"💵 Efectivo: {money(m['cash'])}",
        f"📈 Total: {signed_money(m['total_pl'])} ({signed_pct(m['total_pct'])})",
        f"📉 Hoy: {signed_money(m['daily_pl'])} ({signed_pct(m['daily_pct'])})",
        f"🇨🇴 En pesos: {money_cop(m['value'] * rate)} COP "
        f"(total {signed_money_cop(m['total_pl'] * rate)} COP, "
        f"hoy {signed_money_cop(m['daily_pl'] * rate)} COP)",
        "",
        f"Estado: {'INVERTIDO' if m['invested'] else 'EN EFECTIVO'}",
        signal_line,
        "",
        f"🛒 Compró hoy: {money(m['buys_today'])} ({m['buy_count']})",
        f"💰 Vendió hoy: {money(m['sells_today'])} ({m['sell_count']})",
        f"🔁 Operaciones hoy: {m['ops_today']}",
    ]
    if m["shares"] > 0:
        lines += ["", f"📌 Posición: {es_number(m['shares'], 4)} acciones"]
        if m["avg_entry"] is not None and m["unrealized"] is not None:
            base = m["avg_entry"] * m["shares"]
            upct = m["unrealized"] / base if base else 0.0
            lines.append(
                f"Entrada: {money(m['avg_entry'])} · "
                f"P&L abierto: {signed_money(m['unrealized'])} ({signed_pct(upct)})"
            )
    lines += ["", "Paper trading (dinero ficticio)."]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Reporte diario por Telegram.")
    parser.add_argument("--no-send", action="store_true",
                        help="No enviar a Telegram, solo generar")
    parser.add_argument("--out", default=None,
                        help="Guardar la grafica en este archivo PNG")
    args = parser.parse_args()

    files = find_files()
    state, hist, trades = load_data(files)
    symbol = str(state.get("ticker", "SPY")).upper()
    broker = files["broker"]
    snap = alpaca_snapshot(symbol) if broker == "Alpaca paper" else None
    m = compute_metrics(state, hist, trades, snap)

    price_df = price_history(symbol)
    if price_df is None and {"precio", "sma"}.issubset(hist.columns) and len(hist) >= 2:
        price_df = (hist.set_index("fecha")[["precio", "sma"]]
                    .rename(columns={"precio": "close"}))

    png = build_chart(symbol, broker, hist, m["starting_cash"], price_df)
    caption = build_caption(symbol, broker, m)

    print("\n===== REPORTE =====")
    print(caption)
    print(f"\nGrafica: {len(png) / 1024:.1f} KB")

    if args.out:
        Path(args.out).write_bytes(png)
        print(f"Guardada en: {args.out}")

    if args.no_send:
        print("\nModo --no-send: no se envio a Telegram.")
        return

    if not telegram_configured():
        print("\nTelegram no configurado: faltan TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID.")
        return

    if send_photo(png, caption):
        print("Grafica enviada a Telegram.")
    else:
        print("No se pudo enviar la grafica; envio el texto.")
        send_text(caption)

    if files["html"].exists():
        html_bytes = files["html"].read_bytes()
        filename = f"panel_{symbol}_{m['last_date']}.html"
        if send_document(html_bytes, filename,
                         "📄 Panel completo · abrelo con Chrome"):
            print(f"Panel HTML enviado ({len(html_bytes) / 1024:.1f} KB).")
        else:
            print("No se pudo enviar el panel HTML.")
    else:
        print("No encuentro index.html; no se envia el panel.")


if __name__ == "__main__":
    main()
