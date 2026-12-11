#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Avisos por Telegram para el bot de trading.

Se activa solo si existen estas variables de entorno (en GitHub, como Secrets):
    TELEGRAM_BOT_TOKEN   token que te da @BotFather
    TELEGRAM_CHAT_ID     tu id numerico de chat con el bot

Si no existen, no hace nada y el bot sigue funcionando igual.

Prueba manual:
    python notify.py --test
"""

import os
import sys

import requests


def telegram_configured() -> bool:
    return bool(
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        and os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    )


def _money(value: float) -> str:
    s = f"{value:,.2f}"
    return "$" + s.replace(",", "_").replace(".", ",").replace("_", ".")


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
    try:
        resp = requests.post(
            f"{base}/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        if resp.status_code >= 400:
            print(f"Telegram error {resp.status_code}: {resp.text[:200]}")
            return False
        return True
    except Exception as exc:  # red caida, token invalido, etc.
        print(f"Telegram no disponible: {exc}")
        return False


def send_trade_alert(broker: str, symbol: str, action: str, price: float,
                     amount: float, shares: float, value: float,
                     starting_cash: float, date: str, note: str = "") -> bool:
    """Envia un mensaje cuando hay compra o venta."""
    if not telegram_configured():
        return False

    emoji = "🟢" if action.upper().startswith("C") else "🔴"
    rent = (value / starting_cash - 1.0) if starting_cash else 0.0
    rent_txt = f"{rent * 100:+.2f}%".replace(".", ",")

    lines = [
        f"🤖 {broker} · {symbol}",
        "",
        f"{emoji} {action}",
        f"Fecha: {date}",
        f"Precio: {_money(price)}",
        f"Importe: {_money(amount)}",
        f"Acciones: {shares:.6f}",
        "",
        f"Cartera: {_money(value)} ({rent_txt})",
    ]
    if note:
        lines.extend(["", note])
    return send_telegram("\n".join(lines))


def send_photo(path, caption: str = "") -> bool:
    """Envia una imagen (grafica) con texto debajo."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
    try:
        with open(path, "rb") as f:
            resp = requests.post(
                f"{base}/bot{token}/sendPhoto",
                data={"chat_id": chat_id, "caption": caption[:1000]},
                files={"photo": f},
                timeout=40,
            )
        if resp.status_code >= 400:
            print(f"Telegram error {resp.status_code}: {resp.text[:200]}")
            return False
        return True
    except Exception as exc:
        print(f"Telegram no disponible: {exc}")
        return False


if __name__ == "__main__":
    if "--test" in sys.argv:
        if not telegram_configured():
            print("Faltan TELEGRAM_BOT_TOKEN y/o TELEGRAM_CHAT_ID.")
            sys.exit(1)
        ok = send_telegram(
            "✅ Prueba: tu bot de trading ya puede enviarte avisos.\n\n"
            "Cuando compre o venda, te llegara un mensaje como este."
        )
        print("Mensaje de prueba enviado." if ok else "No se pudo enviar el mensaje de prueba.")
        sys.exit(0 if ok else 1)
    print("Uso: python notify.py --test")
