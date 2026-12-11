# Backtest SPY - barras de 1 hora

Periodo: 2024-01-17 a 2026-12-11 (1059 dias, 5071 barras)
Estrategia: EMA 20/50, banda 0,10%, stop-loss 2,00%
Costes: 1,0 bps + slippage 2,0 bps por orden

## Resultado

| | Estrategia | Comprar y mantener |
|---|---:|---:|
| Retorno total | +10,94% | +49,85% |
| Peor caida | -12,01% | -19,43% |
| Sharpe | 0,45 | 0,97 |
| Tiempo invertido | 63,10% | 100,00% |

## Operaciones

- Operaciones completas: 37
- Ordenes enviadas: 74
- Porcentaje ganador: 40,54%
- Ganancia media: +2,80% | Perdida media: -1,37%

## Consistencia (periodo partido en dos mitades)

| | Estrategia | Comprar y mantener |
|---|---:|---:|
| Primera mitad | +17,67% | +30,96% |
| Segunda mitad | -5,72% | +14,43% |

## Pruebas superadas: 2 de 5

- NO - Gana a comprar y mantener (retorno total)
- OK - Tiene menor caida maxima que comprar y mantener
- NO - Mejor Sharpe que comprar y mantener
- OK - Muestra suficiente (30 o mas operaciones)
- NO - Positiva en las DOS mitades del periodo

## Como leerlo

- Superar las pruebas NO garantiza ganancias futuras. Suspender casi todas es una senal clara de que esta version no sirve tal cual.
- Con solo 1059 dias de datos el resultado es ruidoso, sobre todo en 15 minutos (el historial gratuito es de ~60 dias).
- No incluye impuestos, ni diferencias entre el precio simulado y el real, ni la regla PDT.
- No cambies los parametros hasta que salga bonito: eso es sobreajuste y en vivo falla.

No es asesoramiento financiero.
