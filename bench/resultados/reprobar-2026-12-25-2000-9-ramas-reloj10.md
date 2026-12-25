# Reprobar 2026-12-25-2000 (9-ramas-reloj10)

Los programas aceptados de cada corrida, recomprobados con el probador de este commit. Sin modelo.

| Corrida | probadas antes | probadas ahora | principal antes | principal ahora | ganadas | perdidas |
|---|---|---|---|---|---|---|
| vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-a | 43/50 | **47/50** | 44/50 | 47/50 | 4 | 0 |
| vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b | 42/50 | **38/50** | 46/50 | 38/50 | 5 | 9 |
| vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-a | 36/50 | **40/50** | 40/50 | 42/50 | 4 | 0 |
| vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b | 35/50 | **27/50** | 41/50 | 33/50 | 2 | 10 |

Carga de la máquina (load average de 1 min): al empezar 13.5, máximo 97.1, al acabar 52.2; 10 núcleos.

**Aviso: la máquina iba cargada.** El reloj de red del probador pudo decidir resultados: esta pasada no sirve para medir un cambio.
Tareas cuyo motivo final lleva «(wall clock)»: 0.

## Cambios

- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DH0040 `decode_cyclic` (intento 1)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DH0104 `UniqueDigits` (intento 3)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DT0091 `numpy_unpackbits` (intento 5)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DT0555 `unique` (intento 1)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DH0040 `decode_cyclic` (intento 3)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DH0104 `UniqueDigits` (intento 3)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DJ0125 `difference` (intento 1)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DT0091 `numpy_unpackbits` (intento 2)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DT0555 `unique` (intento 1)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DA0018 `solve`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DA0253 `solve`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0653 `ContainsSequence`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0663 `SmallestListLength`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0703 `ElementAtIndexAfterRotation`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DH0137 `can_arrange`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DJ0171 `Transpose`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DV0112 `SwapFirstAndLast`: undecided (compile: E401)
- vericoding-2026-09-25-1951-sonnet-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DV0157 `ModifyArrayElement`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DJ0125 `difference` (intento 4)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DJ0171 `Transpose` (intento 4)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DT0091 `numpy_unpackbits` (intento 2)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-a: **ganada** DT0276 `LogicalAnd` (intento 1)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DT0091 `numpy_unpackbits` (intento 1)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **ganada** DT0276 `LogicalAnd` (intento 1)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DA0018 `solve`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DA0253 `solve`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DA0285 `solve`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0663 `SmallestListLength`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0703 `ElementAtIndexAfterRotation`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DD0753 `SplitAndAppend`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DJ0171 `Transpose`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DT0088 `LeftShift`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DV0112 `SwapFirstAndLast`: undecided (compile: E401)
- vericoding-2026-09-25-1959-haiku-nuevas-2026-09-12-muestra50-semilla1-ale168-b: **perdida** DV0157 `ModifyArrayElement`: undecided (compile: E401)
