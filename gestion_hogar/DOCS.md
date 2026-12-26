# Gestión del Hogar

Facturas, vencimientos, comprobantes y alquileres del hogar, dentro de Home Assistant.

## Qué hace (versión 0.1)

- **Cuentas** por proveedor y propiedad (Ecogas, EPEC, Aguas, Muni, Rentas, alquiler, expensas, tarjetas). Cada
  cuenta tiene su página con todas sus facturas y pagos, gráfico de evolución (nominal y en pesos de hoy),
  promedio, totales por año, aumento contra la inflación y lo que falta pagar.
- **Facturas** con vencimiento (y 2.º vencimiento), PDF o foto adjunta, y **pagos** con comprobante.
- **Repartos**: cada cuenta tiene un reparto (por ejemplo, "Casa 50/50"). Cada persona ve solo lo que
  comparte y la app calcula "mi parte".
- **Gastos fijos**: generan la factura de cada mes.
- **Alquileres**: contrato con fecha de inicio, índice (ICL o IPC) y cada cuántos meses actualiza. Muestra los
  tramos, el próximo aumento y genera el alquiler del mes con el monto actualizado.
- **Avisos** al celular unos días antes de cada vencimiento (por defecto 5 y 1 días) y el día que vence.
- **Importar** la hoja de gastos del Excel (una fila por mes, una columna por concepto).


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

- **Ganancias:** estima el impuesto anual con tus recibos (proyecta los meses que faltan y el SAC de
  diciembre), lo compara con lo que ya te retuvieron y muestra cuánto baja el impuesto cada deducción. Cargás
  los gastos de SiRADIG (alquiler, prepaga, indumentaria, etc.) y la app aplica porcentaje y tope. Si un
  concepto del recibo no paga Ganancias (un bono exento, por ejemplo), marcalo en "Tus datos". También podés
  subir el PDF del F.572 Web (SiRADIG → "Imprimir" la presentación) y la app carga los totales de cada rubro.

Cotizaciones del dólar: ArgentinaDatos (`api.argentinadatos.com`), valor de venta, una vez por día.

## Facturas por mail (versión 0.3)

En "Correo" cada persona puede cargar su casilla. Para Gmail:

1. Activá la verificación en dos pasos de tu cuenta de Google.
2. Creá una **contraseña de aplicación** (cuenta de Google → Seguridad → Contraseñas de aplicaciones).
3. En la app: servidor `imap.gmail.com`, puerto `993`, tu dirección y esa contraseña.

Una vez por día (a la hora de las tareas) y con el botón "Leer ahora", la app busca en los últimos días los mails de:

| Remitente | Qué carga |
|---|---|
| Ecogas (`factura_digital@ecogas.com.ar`) | total y vencimiento; la cuenta se reconoce por el n.º de cuenta |
| EPEC (`avisos@oficinaepec.com.ar`) | aviso de vencimiento (saldo y vencimiento) y aviso de pago, que se anota en la factura pendiente del mismo monto; la cuenta se reconoce por el contrato o el alias. También la "Factura Digital" (documento, vencimiento y saldo), que no trae contrato: la cuenta se reconoce por el titular cargado en "Número" o por el alias/propiedad en el asunto |
| Aguas Cordobesas (`factura_digital@fd.aguascordobesas.com.ar`) | total, vencimiento, período y n.º de factura; la cuenta se reconoce por la unidad de facturación cargada en "Número" o, si falta, por el domicilio del servicio que coincida con el alias o la propiedad. El PDF está detrás de un link y no se guarda |
| ConsorcioAbierto | 1.º y 2.º vencimiento con sus montos y el link al cupón; la cuenta se reconoce por la unidad o el consorcio |
| Cedulón de expensas en PDF (los remitentes los cargás vos en "Correo") | lee el cedulón adjunto (1.º y 2.º vencimiento) y lo guarda con la factura; la cuenta se reconoce por la cuenta corriente |
| Municipalidad con "Boleta Digital" (`…@municipalidad.com.ar`, por ejemplo Río Ceballos) | cuota, 1.º y 2.º vencimiento y n.º de boleta. **El mail no trae el importe**: la factura se carga con el monto de la cuota anterior de esa cuenta (o $ 0 si es la primera) y una nota que lo avisa; al registrar el pago, el monto pagado queda como monto de la factura. La cuenta se reconoce por el n.º de cuenta de la muni cargado en "Número", o por el nombre del lugar ("Ceballos") en el alias o la propiedad |
| Galicia, BBVA, Naranja X | resumen de tarjeta (vencimiento, total, saldo en dólares, pago mínimo) |

Para que encuentre la cuenta, el proveedor o el alias de la cuenta tiene que decir "Ecogas", "EPEC", "Aguas", "expensas" o
"consorcio", "Muni" o "Tasa", "Galicia", "BBVA" o "Naranja". Si hay más de una cuenta del mismo proveedor, cargá en "Número" el dato
que trae el mail. Los mails que no encuentran cuenta quedan como "sin cuenta" y se reintentan en cada lectura.

**Reenviados:** si una factura te llega a otra casilla (por ejemplo, Hotmail), reenviala a la casilla que lee la app.
Se reconoce por el remitente original que queda en el reenvío ("De: EPEC … <avisos@oficinaepec.com.ar>"). Si hay
varias cuentas de ese proveedor y el mail no trae el número, escribí el alias o la propiedad en el asunto o arriba
del reenvío ("Fw: EPEC mami"). Reenviada a la dirección de comprobantes (+hogar) también se carga como factura.

Naranja X: si a tu casilla llegan resúmenes de otra persona, poné la dirección a la que te llega el tuyo y la app lee
solo esos. Vacío = no lee Naranja.

La app solo lee: no marca mails como leídos, no los mueve ni los borra. La contraseña de aplicación queda en la base
del add-on (en `/data`, que entra en los backups de Home Assistant) y no se muestra nunca en la página.

## Comprobantes de pago

Después de pagar con Mercado Pago (o el homebanking), tocá **Compartir → Gmail** en el comprobante y mandalo a tu
dirección con **+hogar** antes de la arroba (si tu casilla es `nombre@gmail.com`, a `nombre+hogar@gmail.com`).
Si te lo mandás desde tu propia casilla, sirve cualquier dirección tuya con + (por ejemplo `nombre+home@gmail.com`). Gmail lo
entrega en tu casilla de siempre. En la próxima lectura, la app:

1. Lee el comprobante: el texto del mail, el PDF o, si es una imagen, con OCR.
2. Reconoce la cuenta (desde la 0.11): por el número que figura (n.º de cuenta, designación catastral, n.º de cliente),
   por el beneficiario ("AGUAS CORDOBESAS S A") y, si tenés varias cuentas del mismo proveedor, por el alias o la
   propiedad escritos en el **asunto** del mail o porque una sola de ellas ya tuvo una factura de ese mismo monto.
   Tip: el PDF de Mercado Pago no trae el número de cuenta, así que para Rentas o Aguas con varias propiedades
   escribí la propiedad en el asunto al compartir (por ejemplo "Rentas Barros Pasos").
3. Si esa cuenta tiene la factura pendiente, le anota el pago. Si no la tiene cargada, crea la factura con el monto,
   el vencimiento y el período del comprobante. Queda pagada, con el comprobante adjunto.
4. Si no reconoce la cuenta, busca una factura pendiente con el mismo monto (o el del 2.º vencimiento).

Si no puede decidir, el comprobante queda en "Correo → Para asignar", con el motivo. Ahí elegís la factura o la cuenta
(y, si hace falta, corregís el monto). Los que quedan ahí se reintentan solos en cada lectura de la casilla. También
podés subir un comprobante a mano, o seguir usando "Pagar" en cada factura.

## Inversiones (versión 0.8)

En "Personal → Inversiones" registrás compras, ventas y ajustes de acciones, CEDEARs, bonos, ON y FCI.
**La app solo registra: no se conecta a tu broker ni manda órdenes.**

- Cada activo se carga con el ticker de su especie en pesos (GGAL, AAPL, AL30). Si lo compraste con dólares
  (GGALD), poné GGAL y moneda USD: es el mismo activo, y lo podés vender en pesos.
- Cada operación se valoriza en pesos y en dólares MEP con el MEP de su día (el que cargues o el de la serie del
  dólar, que se baja desde 2018). Así ves el resultado en dólares, sin el efecto de la devaluación.
- El costo se calcula por precio promedio ponderado. Las comisiones de compra suman al costo y las de venta restan
  a lo cobrado. No deja vender más de lo que tenías a esa fecha.
- Ajuste: split, cambio de ratio de CEDEAR, dividendo en acciones o canje. Suma (o resta) cantidad sin plata y
  el costo total no cambia.
- Bonos y ON van con el precio cada 100 nominales, como cotizan.
- Dividendo, renta y amortización: el monto neto cobrado va en "precio" (negativo si es un cargo o retención).
  Dividendos y rentas suman al resultado total y se ven por año; una amortización devuelve capital y baja el
  costo del bono.
- "Actualizar precios de mercado" trae el último precio en pesos de BYMA desde data912 (público, sin clave, con
  demora). Los FCI y lo que no aparezca se cargan a mano.
- Importar: subí un CSV (o pegalo) con `fecha;tipo;ticker;clase;moneda;cantidad;precio;comision;tipo_cambio;id_origen;notas`.
  Las filas con un `id_origen` que ya está se saltean, así que podés volver a subir un archivo actualizado.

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
Home Assistant. No guarda claves de bancos ni de portales; sí la contraseña de aplicación del mail, si la cargás.

## Fuentes de índices

- ICL: API de estadísticas del BCRA, variable 40.
- IPC: INDEC, serie `148.3_INIVELNAL_DICI_M_26` de la API de series de tiempo de datos.gob.ar.

Cuando el índice de una fecha todavía no salió, la app lo estima con la variación de los últimos meses y lo
marca con un asterisco. El alquiler del mes se corrige solo si sale el dato y todavía no se pagó.


## Alertas, cierre de mes, descargas y vencimientos (versión 0.10)

- **Para revisar** (en Inicio y por aviso): facturas que no llegaron (la app aprende cada cuánto llega cada cuenta;
  hacen falta 3 facturas) y subas de más del `umbral_aumento` % sobre el promedio de las tres anteriores, ajustado
  por IPC.
- **Cierre de mes:** Más → Cierre de mes. El presupuesto se carga abajo de todo, por propiedad (tu parte, por mes).
- **Descargas:** Más → Descargas. Comprobantes de una propiedad en un mes, o el año completo.
- **Vencimientos:** Más → Vencimientos. Son de cada usuario.
- **Calendario en HA:** en Mi perfil, "Crear mi calendario". Copiá la dirección y agregala en Ajustes →
  Dispositivos y servicios → Agregar integración → Calendario remoto. La dirección solo funciona dentro de la red
  interna de Home Assistant.
- **Sensores:** `sensor.hogar_<tu_nombre>_a_pagar_mes` (con la lista de facturas en los atributos),
  `sensor.hogar_<tu_nombre>_vencidas` y `sensor.hogar_<tu_nombre>_proximo_vencimiento`. Se publican cada hora; si
  HA se reinicia, reaparecen en la hora siguiente.
