# Gestión del Hogar

Facturas, vencimientos, comprobantes y alquileres del hogar, dentro de Home Assistant.

## Qué hace (versión 0.1)

- **Cuentas** por proveedor y propiedad (Ecogas, EPEC, Aguas, Muni, Rentas, alquiler, expensas, tarjetas).
- **Facturas** con vencimiento (y 2.º vencimiento), PDF o foto adjunta, y **pagos** con comprobante.
- **Repartos**: cada cuenta tiene un reparto (por ejemplo, "Casa 50/50"). Cada persona ve solo lo que
  comparte y la app calcula "mi parte".
- **Gastos fijos**: generan la factura de cada mes.
- **Alquileres**: contrato con fecha de inicio, índice (ICL o IPC) y cada cuántos meses actualiza. Muestra los
  tramos, el próximo aumento y genera el alquiler del mes con el monto actualizado.
- **Avisos** al celular unos días antes de cada vencimiento (por defecto 5 y 1 días) y el día que vence.
- **Importar** la hoja de gastos del Excel (una fila por mes, una columna por concepto).

Todavía no lee el mail ni los portales: eso viene en la versión siguiente.

## Personal (versión 0.2)

Sección privada de cada usuario, en "Personal" del menú. Nadie más ve lo que cargás ahí.

- **Recibos de sueldo:** subís uno o varios PDF (con texto, no escaneados). La app lee los conceptos,
  separa haberes, aportes, Ganancias (retenida o devuelta) y otros descuentos, y controla que el neto
  calculado coincida con el impreso. Un recibo repetido (mismo período) no se duplica.
- **Tarjetas:** creá una cuenta de tipo "tarjeta" por cada tarjeta, con tu reparto "Solo …". Para cargar un
  resumen, pegá el texto del mail (Galicia, BBVA o Naranja X): toma vencimiento, total, saldo en dólares y
  pago mínimo, y avisa como cualquier factura.
- **Gráficos:** sueldo básico (llevado a 30 días) contra inflación, sueldo neto nominal y real, sueldo en
  dólares MEP, y dólar oficial, MEP y blue del último año.

Cotizaciones del dólar: ArgentinaDatos (`api.argentinadatos.com`), valor de venta, una vez por día.

## Usuarios

La app no tiene usuarios ni contraseñas propios: usa los de Home Assistant. Para que otra persona la use, creale un
usuario en HA (Configuración → Personas → Usuarios), sin permisos de administrador. La primera vez que entra
aparece en la app y ya se pueden armar repartos compartidos.

## Configuración

| Opción | Qué es |
|---|---|
| `notify_service` | Servicio de notificación por defecto, por ejemplo `notify.mobile_app_mi_celular`. Cada persona puede poner el suyo en "Mi perfil". |
| `dias_aviso` | Días antes del vencimiento en que se avisa. |
| `hora_tareas` | Hora de las tareas diarias: generar gastos del mes, bajar ICL/IPC y mandar avisos. |

## Datos y backups

Todo queda en la carpeta `/data` del add-on (base SQLite y archivos adjuntos), que entra en los backups de
Home Assistant. No guarda claves de bancos ni de portales.

## Fuentes de índices

- ICL: API de estadísticas del BCRA, variable 40.
- IPC: INDEC, serie `148.3_INIVELNAL_DICI_M_26` de la API de series de tiempo de datos.gob.ar.

Cuando el índice de una fecha todavía no salió, la app lo estima con la variación de los últimos meses y lo
marca con un asterisco. El alquiler del mes se corrige solo si sale el dato y todavía no se pagó.
