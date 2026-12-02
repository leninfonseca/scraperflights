# Diagnóstico de fiabilidad — 2 de diciembre de 2026

Se ejecutó un diagnóstico reproducible del código de vuelos, archivos importados, análisis histórico y servidor local. La batería inicial tenía 69 pruebas y pasaba; los fallos siguientes se encontraron añadiendo entradas que no estaban cubiertas. Las correcciones incorporan 19 pruebas nuevas: 88 pruebas en total, además de 500 mutaciones deterministas de entradas dentro de una de ellas.

## Hallazgos reproducidos y corregidos

La prioridad indica impacto sobre los datos y la ejecución; no es una clasificación de vulnerabilidades de seguridad.

| ID | Prioridad | Fallo anterior | Comportamiento corregido |
|---|---|---|---|
| D01 | Media | Se aceptaban adultos decimales/booleanos, maletas booleanas y fechas compactas como `20270115` | Validación de tipos, rangos y fechas canónicas; errores de validación explícitos |
| D02 | Media | Un destino vacío de tipo lista/diccionario podía provocar una excepción o convertirse en un destino predeterminado | Solo `None` significa omisión; los destinos inválidos se rechazan |
| D03 | Alta | Una revalidación sin zona horaria provocaba una excepción; una revalidación futura pasaba el control de frescura | Solo horas con zona y edad entre cero y el TTL pueden considerarse recién revalidadas |
| D04 | Alta | La última fila duplicada ganaba según el orden de entrada; distintas monedas podían compartir identidad | Se conserva la observación más reciente; monedas, transporte y tramo forman parte de la identidad. Precios contradictorios con igual identidad/hora se excluyen de la selección |
| D05 | Alta | Trip.com sobrescribía un tramo si un enlace describía varios vuelos distintos | El paquete ambiguo queda fuera de las referencias extraídas; duplicados idénticos siguen siendo compatibles |
| D06 | Media | Un JSON con comparaciones nulas podía interrumpir todo el histórico; una fila SQLite corrupta detenía las siguientes | Validación de estructuras y profundidad; se aísla el archivo/informe inválido y se conservan los válidos con un aviso |
| D07 | Media | CSV con celdas demasiado grandes producía una excepción sin traducir; una columna extra cuyo valor fuera cero se ignoraba | Error de validación controlado; cero cuenta como contenido al comprobar columnas sobrantes |
| D08 | Media | Un índice negativo de texto compartido XLSX seleccionaba el último texto; se perdían booleanos de Excel | Validación de índices y celdas repetidas; los booleanos se conservan y se validan posteriormente |
| D09 | Alta | Precios con exponentes extremos llegaban a estadística y podían exceder límites numéricos; una salida numérica cero sin época podía quedar como fecha vacía | Importes finitos entre 0 y 10^12, texto numérico limitado a 128 caracteres; cero solo puede ser fecha serial si se aporta una época Excel |
| D10 | Media | Un bloque de hidratación Wego que no fuera una lista producía una excepción | Se comprueba el tipo antes de acceder al bloque y se continúa sin inventar datos |
| D11 | Media | Algunos JSON malformados cerraban la petición sin respuesta útil; una carga parcial podía mantener un hilo esperando indefinidamente | Lector JSON compartido, validación de tamaño/tipo/profundidad y plazo de lectura. Respuestas 400/408/413/415 según el caso; bloqueo liberado antes de enviar el error de guardado |
| D12 | Alta | Un feed podía aceptar segmentos desconectados o una conexión que salía antes de llegar el tramo anterior | Se comprueba continuidad de aeropuertos, orden temporal, horas con zona, tipos de vendedor/referencia y límites de archivo/filas |
| D13 | Media | Una búsqueda sin ninguna fuente ejecutable marcaba cobertura completa por `all([])` | Cero fuentes significa cobertura incompleta; no se hacen llamadas adicionales para ocultar el caso |

## Verificación realizada

- **88 pruebas automáticas**, incluidas las 69 anteriores, pasando con `ResourceWarning` tratado como error.
- **500 mutaciones con semilla fija** sobre precios, fechas, rutas y otros campos; cada entrada termina en registro válido o rechazo controlado, sin excepción inesperada en esa matriz.
- Pruebas HTTP reales contra un servidor local temporal: entradas nulas y tipos incorrectos, origen no permitido, formato incorrecto, JSON profundamente anidado, carga incompleta, búsqueda simultánea y fallo de guardado.
- Una carga incompleta recibió **408** dentro del plazo configurado en la prueba. En producción el plazo de I/O es de 15 segundos; no limita el tiempo total de una búsqueda de proveedores.
- La búsqueda simultánea recibió **409** y el fallo simulado de disco **500**, liberando el bloqueo antes de responder al fallo. Se repitió diez veces el fallo de guardado con comprobación inmediata del bloqueo; esto cubre la carrera entre la respuesta HTTP y el bloque `finally`.
- Validación de sintaxis de todos los JavaScript del visor mediante `node --check`.
- Construcción del paquete `wheel` sin descargar dependencias y comprobación de recursos HTML/JS y módulos incluidos. Arranque de `cli --help` y `viewer --help` desde el paquete extraído en un directorio temporal.
- Archivos del usuario conservados; las pruebas usan datos y directorios temporales.

Pruebas reproducibles:

```cmd
py -W error::ResourceWarning -m unittest discover -s tests -v
```

Primero instala el proyecto con `py -m pip install -e .` si aún no está instalado. En una copia sin instalación editable, puede usarse `PYTHONPATH=src` en Linux; los comandos de uso del README incluyen la instalación para Windows.

Los casos nuevos están en `tests/test_diagnostics.py`. No requieren credenciales ni consultas de inventario a terceros.

## Cambios de contrato relevantes

- Fechas de búsqueda: exclusivamente `YYYY-MM-DD`. Adultos: enteros de 1 a 9; maletas: enteros de 0 a 9. `True` no equivale a un adulto.
- Feeds: máximo 8 MB, 20.000 filas y 64 segmentos por oferta. Las horas de salida y de observación requieren zona horaria; si se proporciona una llegada, también debe ser válida. Las fechas del primer tramo se contrastan en la zona del aeropuerto de origen.
- Los JSON de comparación importados admiten hasta ocho niveles de comparaciones anidadas y 20.000 observaciones.
- Un archivo o informe del histórico inválido se avisa y se omite; no se modifica ni se elimina.
- Los precios duplicados contradictorios se muestran pendientes con `conflicting_duplicate_reference`; no se elige arbitrariamente el más barato.

## Alcance y límites

Es un diagnóstico funcional y de robustez del software, no una garantía de ausencia de fallos. La matriz de 500 mutaciones es finita y no es una exploración exhaustiva de todas las entradas.

En esta ejecución no se volvieron a consultar páginas de proveedores ni se verificó inventario, checkout o reputación comercial. No se midió carga sostenida ni se realizó una nueva inspección visual del navegador. La validación del visor cubrió su sintaxis, rutas HTTP, respuestas y empaquetado. Las pruebas se ejecutaron en Linux/Python 3.12; la escritura y ejecución nativa en Windows siguen sin prueba en esta sesión.

Las limitaciones documentadas de las fuentes permanecen: precios de ruta o por noche no equivalen a totales para fechas concretas; se deben confirmar disponibilidad, impuestos y condiciones en la web del vendedor. Los adaptadores API históricos y fuentes que requieren credenciales no se validaron contra servicios reales.
