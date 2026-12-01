# Cambios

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
