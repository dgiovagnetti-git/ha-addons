# Cambios

## 0.8.0 — 2026-12-01
- Personal → Inversiones: registro de compras y ventas de acciones, CEDEARs, bonos/ON y FCI, en pesos o dólares.
  Tenencia por precio promedio ponderado, resultado no realizado y realizado por venta, importación por CSV y
  precios de mercado de BYMA (data912) o cargados a mano. La app no opera: no manda órdenes al broker.
- Agrega dos tablas (`inversion_operacion`, `inversion_precio`): los datos cargados no cambian.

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
