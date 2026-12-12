#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Conecta el bot a una cuenta PAPER de Alpaca (dinero ficticio, broker real).

- Si existen las variables ALPACA_API_KEY y ALPACA_SECRET_KEY, opera en Alpaca.
- Si no existen, delega en el paper trading local (CSV), para que nada se rompa.

Las claves NUNCA se escriben en el codigo: se leen de variables de entorno
(en GitHub se guardan como "Secrets").

Variables de entorno:
    ALPACA_API_KEY       clave de la cuenta paper
    ALPACA_SECRET_KEY    secreto de la cuenta paper
    ALPACA_SYMBOL        simbolo a operar (por defecto SPY)
    ALPACA_BASE_URL      por defecto https://paper-api.alpaca.markets
    STARTING_CASH        capital inicial para calcular el P&L (ej. 25)
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

import paper_trader as local

try:  # avisos por Telegram (opcional)
    import notify
except Exception:  # si falta notify.py, el bot sigue funcionando
    notify = None

HERE = Path(__file__).parent
ALPACA_STATE = HERE / "alpaca_state.json"
ALPACA_PORTFOLIO = HERE / "alpaca_portfolio.csv"
ALPACA_TRADES = HERE / "alpaca_trades.csv"


# ---------------------------------------------------------------------------
# Cliente minimo de la API de Alpaca
# ---------------------------------------------------------------------------
def _base_url() -> str:
    return os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")


def _headers() -> dict:
    return {
        "APCA-API-KEY-ID": os.environ.get("ALPACA_API_KEY", "").strip(),
        "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET_KEY", "").strip(),
    }


def api(method: str, path: str, **kwargs):
    resp = requests.request(method, _base_url() + path, headers=_headers(), timeout=30, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Alpaca {method} {path} -> {resp.status_code}: {resp.text[:300]}"
        )
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return resp.text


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
    data = api("GET", "/v2/orders", params={"status": "open", "limit": 100, "direction": "desc"})
    return [o for o in (data or []) if o.get("symbol") == symbol]


def place_order(payload: dict) -> dict:
    return api("POST", "/v2/orders", json=payload)


def get_clock() -> dict:
    """Reloj de Alpaca: dice si el mercado esta abierto y a que hora cierra."""
    try:
        return api("GET", "/v2/clock")
    except Exception as exc:
        print(f"No pude leer el reloj de Alpaca: {exc}")
        return {}


def market_has_session(date_iso: str) -> bool | None:
    """True si hubo mercado ese dia. None si no se pudo comprobar."""
    try:
        data = api("GET", "/v2/calendar", params={"start": date_iso, "end": date_iso})
        return bool(data)
    except Exception as exc:
        print(f"No pude leer el calendario de Alpaca: {exc}")
        return None


def archive_old_history(reason: str) -> None:
    """Guarda el historial viejo cuando la cuenta paper se resetea.

    Asi la grafica no muestra un salto enorme entre el capital viejo
    (por ejemplo 100.000 USD) y el capital nuevo (25 USD).
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    for path in (ALPACA_PORTFOLIO, ALPACA_TRADES):
        if not path.exists():
            continue
        target = path.with_name(f"{path.stem}_viejo_{stamp}{path.suffix}")
        try:
            path.rename(target)
            print(f"Historial viejo archivado: {target.name}")
        except OSError as exc:
            print(f"No pude archivar {path.name}: {exc}")
    print(f"Motivo del reinicio: {reason}")


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main() -> None:
    symbol = os.environ.get("ALPACA_SYMBOL", local.TICKER).upper()

    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        print("Sin claves de Alpaca: uso el paper trading local (CSV).")
        local.main()
        return

    # Usamos archivos propios para no mezclar con el paper local.
    local.STATE_FILE = ALPACA_STATE
    local.PORTFOLIO_FILE = ALPACA_PORTFOLIO
    local.TRADES_FILE = ALPACA_TRADES
    local.DASHBOARD_FILE = HERE / "index.html"

    print(f"Conectado a Alpaca PAPER ({_base_url()}) para {symbol}")

    # El bot diario decide DESPUES del cierre y deja la orden para la
    # proxima apertura. Si el mercado esta abierto, no opera ahora.
    clock = get_clock()
    if clock.get("is_open"):
        print("El mercado esta abierto. El bot diario espera al cierre; no opero ahora.")
        return

    # Respetar feriados y fines de semana: si hoy no hubo mercado, no hay nada
    # que decidir (la ultima vela sigue siendo la del dia anterior).
    today = datetime.now(timezone.utc).date().isoformat()
    session = market_has_session(today)
    if session is False:
        print(f"Hoy {today} no hubo mercado (feriado o fin de semana). No opero.")
        return

    # 1) Senal de la estrategia (mismos datos y regla que el resto del bot)
    df = local.download(symbol)
    close = df["Close"].astype(float)
    sma = close.rolling(local.SMA_WINDOW).mean()
    if len(close) < local.SMA_WINDOW + 1:
        raise SystemExit(f"Necesito al menos {local.SMA_WINDOW + 1} dias de datos.")

    last_date = close.index[-1].date().isoformat()
    price = float(close.iloc[-1])
    sma_now = float(sma.iloc[-1])
    signal = 1 if price > sma_now else 0

    # 2) Estado actual de la cuenta
    account = get_account()
    cash = float(account.get("cash", 0.0))
    equity = float(account.get("equity", 0.0))
    buying_power = float(account.get("buying_power", cash))

    position = get_position(symbol)
    qty = float(position["qty"]) if position else 0.0

    previous = {}
    if ALPACA_STATE.exists():
        try:
            previous = json.loads(ALPACA_STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    old_start = float(previous.get("starting_cash") or 0)
    configured_start = float(os.environ.get("STARTING_CASH", "0") or 0)

    # Seguro: si la cuenta tiene mucho mas dinero del configurado, es
    # probable que sea la cuenta equivocada o que falte resetearla.
    if configured_start > 0 and equity > configured_start * 100:
        raise SystemExit(
            f"La cuenta paper diaria tiene ${equity:,.2f} pero STARTING_CASH "
            f"es ${configured_start:,.2f}. Resetea la cuenta paper o corrige "
            f"STARTING_CASH. No opero para evitar comprar demasiado."
        )

    if configured_start > 0:
        starting_cash = configured_start
    else:
        starting_cash = float(previous.get("starting_cash") or equity or local.STARTING_CASH)

    # Si la cuenta paper se reinicio (por ejemplo de 100.000 a 25 USD),
    # el historial viejo ya no sirve: archivarlo para que la grafica no
    # muestre un salto gigante y para que el P&L empiece de nuevo.
    reset_detected = qty == 0 and old_start > 0 and equity < old_start * 0.10
    if reset_detected:
        if configured_start <= 0:
            starting_cash = equity
        archive_old_history(
            f"cuenta reiniciada: {old_start:.2f} -> {equity:.2f}"
        )

    already_ran_today = previous.get("last_date") == last_date

    # 3) Decidir y (si toca) enviar la orden
    action = "nada"
    order = None
    intended_amount = 0.0
    intended_shares = 0.0

    if already_ran_today:
        action = "ya revisado hoy"
    else:
        pending = get_open_orders(symbol)
        if pending:
            action = f"orden pendiente ({pending[0].get('side')})"
        elif signal == 1 and qty == 0:
            amount = round(min(cash, buying_power) * 0.99, 2)
            if amount >= 1.0:
                order = place_order({
                    "symbol": symbol,
                    "notional": f"{amount:.2f}",
                    "side": "buy",
                    "type": "market",
                    "time_in_force": "day",
                })
                intended_amount = amount
                intended_shares = amount / price if price else 0.0
                action = f"COMPRA por ${amount:,.2f}"
            else:
                action = "efectivo insuficiente para comprar"
        elif signal == 0 and qty > 0:
            order = place_order({
                "symbol": symbol,
                "qty": f"{qty:.9f}",
                "side": "sell",
                "type": "market",
                "time_in_force": "day",
            })
            intended_amount = qty * price
            intended_shares = qty
            action = f"VENTA de {qty:.6f} acciones"

    # 4) Releer la cuenta (la orden puede haberse ejecutado o quedar en cola)
    account = get_account()
    position = get_position(symbol)
    qty_now = float(position["qty"]) if position else 0.0
    cash_now = float(account.get("cash", 0.0))
    equity_now = float(account.get("equity", 0.0))

    if order is not None:
        local.append_trade({
            "fecha": last_date,
            "ticker": symbol,
            "accion": "COMPRA" if order.get("side") == "buy" else "VENTA",
            "precio": round(price, 4),
            "acciones": round(intended_shares, 6),
            "importe": round(intended_amount, 2),
            "coste": 0.0,
        })

    state = {
        "ticker": symbol,
        "cash": cash_now,
        "shares": qty_now,
        "last_signal": signal,
        "last_date": last_date,
        "starting_cash": starting_cash,
    }
    ALPACA_STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")

    local.append_portfolio({
        "fecha": last_date,
        "ticker": symbol,
        "precio": round(price, 4),
        "sma": round(sma_now, 4),
        "senal": "INVERTIDO" if signal else "EFECTIVO",
        "acciones": round(qty_now, 6),
        "efectivo": round(cash_now, 2),
        "valor_cartera": round(equity_now, 2),
    })

    local.write_dashboard(state, symbol, local.SMA_WINDOW, starting_cash, price, sma_now, signal)

    if notify is not None and order is not None:
        side = order.get("side", "")
        action_txt = "COMPRA" if side == "buy" else "VENTA"
        sent = notify.send_trade_alert(
            "Alpaca paper", symbol, action_txt, price, intended_amount,
            intended_shares, equity_now, starting_cash, last_date,
            note="Orden enviada. Si el mercado esta cerrado, se ejecutara en la proxima apertura.",
        )
        if sent:
            print("Aviso de Telegram enviado.")

    # 5) Resumen legible
    print("\n===== ALPACA PAPER =====")
    print(f"Simbolo       : {symbol}")
    print(f"Fecha cierre  : {last_date}")
    print(f"Precio        : {price:.2f}")
    print(f"SMA{local.SMA_WINDOW}       : {sma_now:.2f}")
    print(f"Senal         : {'INVERTIDO (precio > media)' if signal else 'EN EFECTIVO (precio < media)'}")
    print(f"Accion        : {action}")
    print(f"Acciones      : {qty_now:.6f}")
    print(f"Efectivo      : ${cash_now:,.2f}")
    print(f"Patrimonio    : ${equity_now:,.2f}")
    print(f"Rentabilidad  : {(equity_now / starting_cash - 1) * 100:+.2f}% (desde el inicio)")
    print("\nPanel visual  : index.html")


if __name__ == "__main__":
    main()
