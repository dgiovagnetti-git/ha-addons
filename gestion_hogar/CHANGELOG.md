# Cambios

## 0.14.0 — 2026-12-25
- **Aguas Cordobesas ("Factura Digital"):** se leen los mails de `factura_digital@fd.aguascordobesas.com.ar`. Antes ni se
  buscaban: el remitente no era conocido. Se cargan el total, el vencimiento, el período y el n.º de factura.
- La cuenta se reconoce por la unidad de facturación cargada en "Número". Si no está cargada y hay más de una cuenta de
  Aguas, se elige por el domicilio del servicio que trae el mail, si coincide con el alias o la propiedad.
- El PDF está detrás de un link: no se guarda con la factura. Las novedades que manda Aguas desde otras direcciones no
  se leen.

## 0.13.2 — 2026-12-17
- **Comprobantes mandados a otra dirección con +:** un comprobante que te mandás a vos mismo a una dirección con +
  distinta de +hogar (por ejemplo +home) no se leía nunca: la app solo buscaba los mails a +hogar. Ahora también
  toma como comprobante lo que te mandás desde tu propia casilla a cualquier dirección tuya con +. Lo que te manda
  otra persona sigue teniendo que ir a +hogar.

## 0.13.1 — 2026-12-16
- Arregla "Internal Server Error" al abrir una factura con 2.º vencimiento y sin monto para ese vencimiento (la
  boleta de la Municipalidad de Río Ceballos no trae importes). Ahora muestra "sin monto".

## 0.13.0 — 2026-12-16
- **Municipalidad de Río Ceballos ("Boleta Digital"):** se leen los mails de `…@municipalidad.com.ar` ("CUOTA 12,
  TASA POR SERVICIO A LA PROPIEDAD"). Antes ni se buscaban: el remitente no era conocido. De la tabla "Boletas
  Corrientes" se toman la cuota, el 1.º y 2.º vencimiento y el n.º de boleta.
- Ese mail **no trae el importe** (está en la boleta, detrás de un link). La factura se carga con el monto de la cuota
  anterior de la cuenta, o $ 0 si no hay ninguna, con la nota "Monto estimado". El primer pago que se registre
  (a mano, por comprobante o desde "Para asignar") fija el monto de la factura y saca la nota.
- La cuenta se reconoce por el n.º de cuenta de la muni cargado en "Número" (aunque la cuenta no se llame "Muni"), o
  por el lugar del remitente ("rioceballos-…") que coincida con el alias o la propiedad.

## 0.12.0 — 2026-12-15
- **Facturas reenviadas:** una factura que llega a otra casilla y se reenvía a la que lee la app ahora se reconoce
  por el remitente original que queda en el reenvío ("De: EPEC - Factura Digital <avisos@oficinaepec.com.ar>",
  Outlook y Gmail). Antes se buscaban solo los mails *de* los remitentes conocidos, así que el reenvío ni se leía.
  Se buscan también los mails con "FW", "RV:" o "Reenv" en el asunto que nombran a un remitente conocido.
- **EPEC "Factura Digital":** lee el formato nuevo (titular y tabla Documento / Vencimiento / Saldo, año en dos
  dígitos y montos como "$ 17663,4"). No trae contrato: la cuenta se reconoce por el titular cargado en "Número",
  o por el alias o la propiedad escritos en el asunto o arriba del reenvío ("Fw: EPEC mami").
- Si hay varias cuentas del mismo proveedor y el mail no trae número, el alias o la propiedad en el asunto también
  sirven para elegir la cuenta (como en los comprobantes).
- Una factura reenviada a la dirección de comprobantes (+hogar) se carga como factura, no como comprobante.

## 0.11.0 — 2026-12-04
- **Comprobantes de Mercado Pago / Mercado Libre reconocidos solos.** Antes ninguno se asignaba:
  - El monto no se leía: el PDF trae los centavos pegados ("$ 10.16000" = $ 10.160,00), la imagen lo muestra sin
    centavos ("$ 19.220") y el ticket de Rapipago en formato inglés ("$19,220.00"). Ahora se leen los tres.
  - Solo se buscaba una factura pendiente con el mismo monto. Ahora primero se reconoce la **cuenta**: por el número
    (n.º de cuenta, designación catastral, n.º de cliente), por el beneficiario ("AGUAS CORDOBESAS S A") y, si hay
    varias cuentas de ese proveedor, por el alias o la propiedad escritos en el asunto del mail ("Agua 9 de Julio")
    o porque una sola de ellas ya tuvo una factura de ese mismo monto (cuotas de Rentas).
  - Si la factura de esa cuenta no estaba cargada, **se crea con los datos del comprobante** (monto, vencimiento,
    período) y queda pagada. Si ya estaba marcada pagada a mano, se le adjunta el comprobante.
  - El mismo comprobante mandado dos veces no se carga dos veces (n.º de operación de Mercado Pago).
- Lee también la fecha larga ("Viernes, 4 de diciembre de 2026"), el vencimiento y el "Periodo a Pagar".
- **Para asignar:** se reintentan solos en cada lectura de la casilla (y con el botón "Volver a intentar"), así que
  los que ya estaban ahí se asignan al actualizar. A mano se puede elegir una cuenta (crea la factura) además de una
  factura pendiente, y corregir el monto.

## 0.10.4 — 2026-12-03
- **Expensas de ConsorcioAbierto:** si el remitente de ConsorcioAbierto también está en "Remitentes de cedulones",
  el mail se mandaba al lector de cedulones en PDF y, como no trae PDF, quedaba "sin datos". Ahora, si no hay
  cedulón, se lee con el lector de ConsorcioAbierto.
- **Resumen de Visa Galicia:** lee el formato nuevo del mail ("Vencimiento: 04/12/2026", "Total en pesos").
- "Volver a leer" ya no da "Not Found" si la página quedó vieja: lee la casilla igual.
- Los mails que quedaron sin datos se vuelven a leer solos una vez más en la próxima lectura.

## 0.10.3 — 2026-12-03
- **Volver a leer:** en Correo, los mails que quedaron "ignorado", "sin cuenta" o con error tienen un botón para
  olvidarlos y leerlos de nuevo (por ejemplo, después de corregir una cuenta o de actualizar la app).
- Cuando un mail de un remitente conocido queda sin datos, el log del add-on muestra el texto que recibió el lector,
  para poder ver por qué.

## 0.10.2 — 2026-12-02
- **Expensas a la cuenta correcta:** las expensas de ConsorcioAbierto y los cedulones van también a cuentas de
  tipo "expensas" aunque su nombre no diga "expensas" ni "consorcio" (por ejemplo "Lote Río Ceballos" o
  "Exp Lote"). Y si una cuenta tiene cargado como número o alias exactamente la unidad o el consorcio que trae el
  mail (por ejemplo "M23 L10"), se usa esa, se llame como se llame.
- En Correo, la columna "Detalle" (por qué un mail quedó sin cargar) ahora se ve también en el celular.

## 0.10.1 — 2026-12-02
- **Expensas de ConsorcioAbierto:** el mail se descartaba como "no trae monto ni vencimiento". La app lee la
  versión HTML del mail, donde la fecha y el monto de cada vencimiento van en negrita, y al pasarla a texto
  quedaban con espacios ("1º vencimiento ( 14/12 ):") que el lector no esperaba. Ahora los acepta.
- Los mails que habían quedado descartados por falta de datos antes de esta versión se vuelven a leer solos en
  la próxima lectura del correo.

## 0.10.0 — 2026-12-02
- **Factura que no llegó:** si una cuenta que llega todos los meses (o cada dos, o una vez por año) no trae su
  factura cerca de la fecha en que suele vencer, avisa al celular y lo muestra en Inicio, en "Para revisar".
- **Suba fuera de lo normal:** si una factura supera en más del 30 % (opción `umbral_aumento`) al promedio de las
  tres anteriores de la cuenta, ajustadas por inflación, avisa y lo marca en Inicio y en la factura. No aplica a
  tarjetas, alquileres ni gastos fijos.
- **Aviso de vencida:** además de los días antes y el día del vencimiento, avisa al día siguiente si quedó sin pagar.
- **Cierre de mes** (Más → Cierre de mes): tu parte del mes por propiedad, contra el mismo mes del año anterior
  (también en pesos de hoy, por IPC), contra un presupuesto mensual por propiedad y lo que falta pagar; los
  últimos 12 meses. Del 1 al 3 de cada mes llega un aviso con el cierre del mes anterior.
- **Descargas** (Más → Descargas, o "Comprobantes" en Propiedades): ZIP con los comprobantes de pago de una
  propiedad en un mes (por período de la factura o por fecha de pago, con o sin las facturas), para rendir a la
  inmobiliaria, y ZIP del año completo en carpetas por propiedad y cuenta. Los dos incluyen resumen.csv.
- **Vencimientos** que no son facturas (VTV, seguro, licencia, garantía, matafuego): fecha, cada cuánto se
  repite, aviso unos días antes, adjunto, botón "Renovado" que pasa al próximo ciclo. Aparecen en Inicio.
- **Home Assistant:** sensores `sensor.hogar_<usuario>_a_pagar_mes`, `_vencidas` y `_proximo_vencimiento`
  (cada hora), y calendario de vencimientos para la integración "Calendario remoto" (Mi perfil).
- **Inversiones:** rendimiento de la tenencia contra la inflación (lo invertido llevado a pesos de hoy por IPC),
  además de en dólares MEP y en pesos, en total y por activo.
- Borrar una factura que ya tenía avisos mandados ya no falla.
- Agrega cuatro tablas (`aviso_usuario`, `vencimiento`, `presupuesto`, `calendario_token`): los datos cargados no
  cambian.

## 0.9.1 — 2026-12-01
- Botón "Volver" en las páginas de detalle: una cuenta, una factura, un recibo, un contrato de alquiler y los
  formularios de cuenta y factura. Si llegaste desde otra pantalla de la app, vuelve a esa misma (con sus filtros);
  si no, va a la lista correspondiente (por ejemplo, de una cuenta a Cuentas).

## 0.9.0 — 2026-12-01
- Rediseño visual pensado para el celular. Abajo hay un menú fijo con Inicio, Facturas, Cuentas, Personal y "Más"
  (Propiedades, Repartos, Gastos fijos, Alquileres, Correo, Importar, Mi perfil). En la compu, el mismo menú va arriba.
- En el celular, las tablas pasan a verse como talones: arriba qué es y cuánto, abajo el detalle (vencimiento, tu
  parte, etc.) y el estado. Las vencidas llevan un borde rojo. Ya no hace falta deslizar de costado.
- Inicio destaca lo que falta pagar en el mes y cuántas facturas están vencidas.
- En la página de una cuenta se ven las últimas 12 facturas; las anteriores quedan en "Ver las facturas anteriores".
- Nueva tipografía (Atkinson Hyperlegible Next, licencia OFL, incluida en el add-on: no se descarga de internet),
  colores nuevos en modo claro y oscuro, botones y campos más grandes para el dedo, gráficos más legibles.
- Sin cambios en la base de datos.
## 0.8.1 — 2026-12-01
- Inversiones: dividendos, rentas y amortizaciones en efectivo (tipos nuevos de operación, con el monto cobrado en
  "precio"; negativo = cargo o retención). Se ven por activo, en totales ("Dividendos y rentas cobrados" y
  "Resultado total") y por año, en dólares MEP y en pesos. Una amortización baja el costo del bono.
- Sin cambios en la base de datos.

## 0.8.0 — 2026-12-01
- Personal → Inversiones: compras, ventas y ajustes (split, dividendo en acciones, canje) de acciones, CEDEARs,
  bonos/ON y FCI. Cada activo es uno solo aunque se compre en dólares y se venda en pesos; la tenencia y el
  resultado (no realizado y por venta) se ven en pesos y en dólares MEP, con el MEP del día de cada operación.
  Importación de un CSV (archivo o texto) que no duplica lo ya cargado, y precios de BYMA (data912) o a mano.
  La app no opera: no manda órdenes al broker.
- La serie del dólar se baja desde 2018 (antes desde 2024): la primera actualización completa lo que falte.
- Agrega dos tablas (`inversion_operacion`, `inversion_precio`): los datos cargados no cambian.

## 0.7.0 — 2026-12-01
- Página por cuenta (Cuentas → elegí una, por ejemplo "Ecogas · Barros Pasos"): todas sus facturas con fecha de
  pago, factura y comprobante; gráfico de evolución mes a mes con la misma serie llevada a pesos de hoy por IPC;
  último monto y variación contra el anterior; aumento en 12 meses contra la inflación del mismo período;
  promedio mensual y total de los últimos 12 meses; total del año (y tu parte) comparado con el año anterior;
  lo que falta pagar y el próximo vencimiento; totales por año; gastos fijos y contratos de la cuenta.
- La lista de Cuentas muestra el último monto y el total de los últimos 12 meses. "Editar cuenta" pasa a
  /cuentas/{id}/editar. Desde una factura, el nombre de la cuenta lleva a su página.
- Sin cambios en la base de datos.

## 0.6.0 — 2026-12-01
- Personal → Ganancias: importa las deducciones desde el PDF del F.572 Web de SiRADIG. Toma el total de cada
  rubro de la sección "Deducciones y desgravaciones" y lo asigna al rubro de la app (indumentaria, alquiler,
  prepaga, etc.). Volver a subirlo reemplaza lo importado antes; las deducciones cargadas a mano no se tocan.
- Del PDF no se guarda el CUIT, el domicilio ni los proveedores. Sin tablas nuevas.

## 0.5.0 — 2026-12-01
- Personal → Ganancias: estimación anual del impuesto con las tablas de ARCA (julio–diciembre 2026), proyección de
  los meses que faltan y del SAC de diciembre, comparación con lo retenido en los recibos, deducciones de SiRADIG
  con su porcentaje y tope, conceptos exentos y cargas de familia.
- La página Personal muestra accesos directos a Recibos, Ganancias, Gráficos y Tarjetas.
- Agrega dos tablas (`ganancias_config`, `deduccion_ganancias`).

## 0.4.0 — 2026-12-01
- Comprobantes de pago: los que mandás a tu dirección con +hogar (por ejemplo desde "Compartir" de Mercado Pago) o
  subís en "Correo" se leen (PDF, texto o imagen con OCR), se asignan a la factura pendiente del mismo monto y la
  marcan pagada con el comprobante adjunto. Si no hay una sola que coincida, quedan en "Correo" para asignar a mano.
- La imagen del add-on incluye tesseract (OCR en español).
- Solo agrega una tabla nueva (`comprobante_pendiente`).

## 0.3.0 — 2026-12-01
- Facturas por mail (IMAP): cada usuario configura su casilla en "Correo" y la app lee una vez por día los mails
  de Ecogas, EPEC (factura y aviso de pago), ConsorcioAbierto, cedulones de expensas en PDF y los
  resúmenes de Galicia, BBVA y Naranja X. Carga cada factura en la cuenta que corresponde y avisa al celular.
- Solo agrega tablas nuevas (`correo_config`, `mail_leido`): los datos cargados no cambian.

## 0.2.0 — 2026-12-01
- Sección Personal: recibos de sueldo en PDF con lectura automática, resúmenes de tarjeta pegando el mail
  (Galicia, BBVA, Naranja X), gráficos de sueldo contra inflación y dólar, y cotizaciones diarias de
  dólar oficial, MEP y blue.

## 0.1.1 — 2026-12-01
- Corrige el error "Solo se accede por el ingress de Home Assistant" al abrir la app desde el panel lateral:
  uvicorn tomaba la IP del navegador del encabezado X-Forwarded-For en lugar de la del Supervisor.

## 0.1.0 — 2026-11-30
- Primera versión: cuentas, propiedades, repartos, facturas con adjuntos, pagos con comprobante, gastos fijos,
  contratos de alquiler con ICL/IPC, avisos por `notify` e importación del Excel.
