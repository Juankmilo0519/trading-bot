# Backtest SPY - barras de 15 minutos

Periodo: 2026-09-18 a 2026-12-11 (84 dias, 1546 barras)
Estrategia: EMA 20/50, banda 0,10%, stop-loss 2,00%
Costes: 1,0 bps + slippage 2,0 bps por orden

## Resultado

| | Estrategia | Comprar y mantener |
|---|---:|---:|
| Retorno total | -9,97% | -7,09% |
| Peor caida | -11,17% | -11,70% |
| Sharpe | -4,18 | -1,63 |
| Tiempo invertido | 40,88% | 100,00% |

## Operaciones

- Operaciones completas: 10
- Ordenes enviadas: 20
- Porcentaje ganador: 10,00%
- Ganancia media: +0,95% | Perdida media: -1,26%

## Consistencia (periodo partido en dos mitades)

| | Estrategia | Comprar y mantener |
|---|---:|---:|
| Primera mitad | -3,86% | +0,85% |
| Segunda mitad | -6,35% | -7,87% |

## Pruebas superadas: 1 de 5

- NO - Gana a comprar y mantener (retorno total)
- OK - Tiene menor caida maxima que comprar y mantener
- NO - Mejor Sharpe que comprar y mantener
- NO - Muestra suficiente (30 o mas operaciones)
- NO - Positiva en las DOS mitades del periodo

## Como leerlo

- Superar las pruebas NO garantiza ganancias futuras. Suspender casi todas es una senal clara de que esta version no sirve tal cual.
- Con solo 84 dias de datos el resultado es ruidoso, sobre todo en 15 minutos (el historial gratuito es de ~60 dias).
- No incluye impuestos, ni diferencias entre el precio simulado y el real, ni la regla PDT.
- No cambies los parametros hasta que salga bonito: eso es sobreajuste y en vivo falla.

No es asesoramiento financiero.
