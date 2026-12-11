# Bot de trading para acciones/ETFs (paper trading)

Un bot **simple y honesto** para probar una idea de trading con ETFs o acciones,
primero con datos históricos (backtest) y luego con **dinero ficticio**
(paper trading). No conecta dinero real.

> ⚠️ **Importante:** ningún bot garantiza ganancias. La mayoría de bots de
> minoristas pierden dinero. Esto es una herramienta educativa. Empieza siempre
> con paper trading (dinero falso) y no arriesgues dinero que no puedas perder.

---

## La estrategia en 1 minuto

Se llama **seguimiento de tendencia** y es de las más estudiadas que existen:

- Si el precio de cierre está **por encima** de su media móvil de 200 días → estás **invertido**.
- Si está **por debajo** → estás **en efectivo** (fuera del mercado).

La idea: acompañar las subidas largas y salir cuando la tendencia se rompe, para
evitar las caídas grandes. No predice nada; solo reacciona.

## Resultados del backtest (ejemplo real)

SPY (ETF del S&P 500), datos 2005 → 2026, con costes de 0.05% por operación:

| Estrategia              | Retorno total | CAGR  | Volatilidad | Sharpe | Peor caída |
|-------------------------|---------------|-------|-------------|--------|------------|
| SPY con media de 200    | +416%         | 7.8%  | 11.5%       | 0.71   | **-21.5%** |
| SPY comprar y mantener  | +775%         | 10.4% | 18.9%       | 0.62   | -55.2%     |

**Cómo leerlo:** la estrategia gana *menos* que simplemente comprar y mantener,
pero con **menos de la mitad de la peor caída** y mejor relación
retorno/riesgo (Sharpe). Es un intercambio: renuncias a algo de rentabilidad a
cambio de dormir más tranquilo. Eso es lo normal en este tipo de sistemas.

---

## Archivos del proyecto

```
trading-bot/
├── backtest.py                     # prueba la estrategia con datos históricos
├── paper_trader.py                 # simula el bot con dinero ficticio
├── requirements.txt                # librerías necesarias
├── README.md                       # esta guía
└── .github/workflows/paper_trade.yml  # hace que corra solo en GitHub
```

---

## Cómo usarlo (elige UNA opción)

### Opción A — Pídemelo aquí mismo (lo más fácil)

No instalas nada. En el chat escríbeme, por ejemplo:

- "Haz el backtest con QQQ"
- "Prueba con AAPL desde 2015"
- "Corre el paper trading de hoy con SPY"

Yo ejecuto el código en este entorno y te muestro resultados y gráfico.

### Opción B — Google Colab desde el celular (sin instalar)

1. Entra a **colab.research.google.com** y crea un *Nuevo notebook*.
2. Toca el ícono de carpeta (📁, izquierda) → **Subir** → sube `backtest.py`.
3. En una celda escribe y ejecuta:

   ```python
   !pip install -q yfinance pandas matplotlib
   !python backtest.py --ticker SPY
   ```

4. Al final verás la tabla de resultados y podrás descargar `grafico_SPY.png`.

### Opción C — GitHub Actions (el bot corre solo todos los días)

Así el paper trading se ejecuta automáticamente de lunes a viernes, sin tener el
celular encendido. Necesitas una cuenta gratis de GitHub.

1. **Crea cuenta** en github.com y un repositorio **privado** llamado `trading-bot`.
2. **Sube los archivos.** Descomprime `trading-bot.zip` en el celular. En el
   repo: *Add file → Upload files* y sube `backtest.py`, `paper_trader.py`,
   `requirements.txt` y `README.md` (no subas el ZIP ni las imágenes).
   Para el workflow, como va dentro de una carpeta, usa
   *Add file → Create new file*, escribe este nombre exacto:
   `.github/workflows/paper_trade.yml`
   y pega dentro el contenido de ese archivo (te lo doy en el chat).
3. **Da permiso de escritura:** *Settings → Actions → General → Workflow
   permissions* → marca **Read and write permissions** → *Save*.
4. **Pruébalo:** pestaña *Actions* → *Paper trading diario* → *Run workflow*.
5. Listo. La primera ejecución creará `paper_state.json`,
   `paper_portfolio.csv` y (si hay operación) `paper_trades.csv`. A partir de
   ahí se actualizan solos cada día laborable.

> Nota: en el plan gratis, GitHub a veces retrasa las tareas programadas y las
> desactiva tras ~60 días sin actividad en el repo. Si pasa, entra a *Actions* y
> dale *Enable workflow*.

---

## Cómo cambiar de ETF o acción

Abre el archivo (`backtest.py` o `paper_trader.py`) y cambia esta línea:

```python
TICKER = "SPY"     # prueba QQQ, VOO, VTI, AAPL, MSFT...
```

Otros ajustes útiles:

| Variable        | Qué hace                              | Valor por defecto |
|-----------------|---------------------------------------|-------------------|
| `SMA_WINDOW`    | Días de la media móvil                | 200               |
| `START`         | Desde qué fecha descargar (backtest)  | 2005-01-01        |
| `STARTING_CASH` | Dinero ficticio inicial               | 10.000            |
| `COST_RATE`     | Coste por operación                   | 0.05%             |

---

## Preguntas frecuentes

**¿Esto me va a hacer ganar dinero?**
No está garantizado. El backtest muestra el pasado; el futuro puede ser distinto.

**¿Puedo perder dinero?**
En paper trading no, es dinero falso. Si algún día lo conectas a un bróker real,
sí: podrías perder todo o parte de tu capital.

**¿Cuánto dinero necesito para empezar?**
Para aprender, cero. Paper trading con 10.000 ficticios es suficiente.

**¿Y para operar con dinero real?**
Haría falta un bróker con API (por ejemplo Alpaca en EE.UU., o Interactive
Brokers). Eso es otro paso, con más riesgo y más requisitos legales/fiscales
según tu país. No lo hagas hasta entender bien el backtest y el paper trading.

---

## Aviso de riesgo

Este software se ofrece con fines educativos, "tal cual", sin garantía de
ningún tipo. No es asesoramiento financiero. El trading conlleva riesgo de
pérdida. Úsalo bajo tu responsabilidad.
