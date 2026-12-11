#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Estrategia compartida: la usan EL BACKTEST y EL BOT EN VIVO.
Asi lo que pruebas es exactamente lo que opera.

Regla (barras de 1 hora o 15 minutos):
  - ENTRAR  cuando la EMA rapida supera a la EMA lenta por mas de `band`.
  - SALIR   cuando la EMA rapida cae por debajo de la lenta por mas de `band`.
  - Entre medias (zona neutra) se mantiene lo que ya habia.
    Esa "banda" evita entrar y salir sin parar cuando las medias se cruzan
    muchas veces seguidas (el mayor enemigo de las estrategias rapidas).
  - STOP-LOSS: si el cierre cae `stop` (ej. 2%) bajo el precio de entrada, sale
    y NO vuelve a entrar hasta que la tendencia se haya girado a bajista.

Las decisiones se toman con el CIERRE de cada barra y se ejecutan en la barra
siguiente (nunca "ve el futuro").
"""

import numpy as np
import pandas as pd


def compute(close: pd.Series, fast: int = 20, slow: int = 50,
            band: float = 0.001, stop: float = 0.02) -> pd.DataFrame:
    """Devuelve ema_fast, ema_slow, trend (1/0) y position (1/0) por barra."""
    c = close.astype(float)
    ef = c.ewm(span=fast, adjust=False).mean()
    es = c.ewm(span=slow, adjust=False).mean()

    cv, fv, sv = c.values, ef.values, es.values
    n = len(c)
    trend = np.zeros(n)
    pos = np.zeros(n)

    t = 0            # tendencia (con banda)
    p = 0            # posicion deseada
    entry = 0.0      # precio de entrada simulado
    blocked = False  # bloqueado tras un stop-loss

    for i in range(n):
        if i < slow:          # calentamiento: las EMAs aun no son fiables
            continue
        up = fv[i] > sv[i] * (1.0 + band)
        down = fv[i] < sv[i] * (1.0 - band)
        if up:
            t = 1
        elif down:
            t = 0

        if blocked and down:
            blocked = False

        if p == 1:
            if stop and cv[i] <= entry * (1.0 - stop):
                p = 0
                blocked = True
            elif down:
                p = 0
        else:
            if up and not blocked:
                p = 1
                entry = cv[i]

        trend[i] = t
        pos[i] = p

    return pd.DataFrame(
        {"ema_fast": ef, "ema_slow": es, "trend": trend, "position": pos},
        index=c.index,
    )
