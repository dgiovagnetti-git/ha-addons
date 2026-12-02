"""Integración con Home Assistant: sensores con lo que falta pagar y calendario de vencimientos (ICS).

- Sensores: la app publica por la API de HA (homeassistant_api) tres sensores por usuario. Se actualizan cada
  hora y después de las tareas diarias. Si HA se reinicia, vuelven en la próxima actualización.
- Calendario: un archivo ICS por usuario, protegido con una clave larga, que se agrega en HA con la integración
  "Calendario remoto" (Remote Calendar). Solo es accesible dentro de la red interna de HA.
"""
from __future__ import annotations

import logging
import re
import secrets
import socket
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .indices import sumar_meses
from .models import CATEGORIAS_VENCIMIENTO, CalendarioToken, Factura, Usuario, Vencimiento, facturas_visibles

log = logging.getLogger(__name__)
PUERTO = 8099


@dataclass
class EstadoMes:
    """Lo que muestra Inicio: falta pagar en el mes, vencidas y próximas."""

    periodo: str
    vencidas: list[Factura] = field(default_factory=list)
    proximas: list[Factura] = field(default_factory=list)
    total_mes: Decimal = Decimal(0)
    mi_parte: Decimal = Decimal(0)
    pendiente_mes: Decimal = Decimal(0)


def estado_mes(facturas: list[Factura], usuario_id: str, hoy: date) -> EstadoMes:
    e = EstadoMes(f"{hoy.year:04d}-{hoy.month:02d}")
    abiertas = sorted([f for f in facturas if not f.pagada], key=lambda f: f.proximo_vencimiento(hoy))
    e.vencidas = [f for f in abiertas if f.estado(hoy) == "vencida"]
    e.proximas = [f for f in abiertas if f.estado(hoy) == "pendiente"]
    del_mes = [f for f in facturas if f.periodo == e.periodo]
    e.total_mes = sum((f.monto_vigente(hoy) for f in del_mes), Decimal(0))
    e.mi_parte = sum((f.monto_vigente(hoy) * f.cuenta.reparto.porcentaje_de(usuario_id) / 100 for f in del_mes),
                     Decimal(0))
    e.pendiente_mes = sum((f.monto_vigente(hoy) - f.pagado for f in del_mes if not f.pagada), Decimal(0))
    return e


def facturas_recientes(db: Session, usuario_id: str, hoy: date) -> list[Factura]:
    return list(db.scalars(facturas_visibles(usuario_id).where(Factura.vencimiento >= sumar_meses(hoy, -3))))


# ---------- sensores ----------


def slug(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_") or "usuario"


def sensores(usuario: Usuario, e: EstadoMes, hoy: date) -> dict[str, dict]:
    """entity_id → {state, attributes} para un usuario."""
    s = slug(usuario.nombre)
    prox = e.proximas[0] if e.proximas else None
    lista = [{"cuenta": f.cuenta.nombre, "vence": f.proximo_vencimiento(hoy).isoformat(),
              "monto": float(f.monto_vigente(hoy) - f.pagado), "estado": f.estado(hoy)}
             for f in (e.vencidas + e.proximas)[:10]]
    return {
        f"sensor.hogar_{s}_a_pagar_mes": {
            "state": f"{e.pendiente_mes:.2f}",
            "attributes": {"friendly_name": f"Hogar · falta pagar en el mes ({usuario.nombre})",
                           "unit_of_measurement": "ARS", "device_class": "monetary", "icon": "mdi:cash-clock",
                           "total_mes": float(e.total_mes), "mi_parte": float(e.mi_parte), "facturas": lista},
        },
        f"sensor.hogar_{s}_vencidas": {
            "state": str(len(e.vencidas)),
            "attributes": {"friendly_name": f"Hogar · facturas vencidas ({usuario.nombre})",
                           "icon": "mdi:alert-circle-outline",
                           "facturas": [x for x in lista if x["estado"] == "vencida"]},
        },
        f"sensor.hogar_{s}_proximo_vencimiento": {
            "state": prox.proximo_vencimiento(hoy).isoformat() if prox else "unknown",
            "attributes": {"friendly_name": f"Hogar · próximo vencimiento ({usuario.nombre})",
                           "device_class": "date", "icon": "mdi:calendar-clock",
                           "cuenta": prox.cuenta.nombre if prox else None,
                           "monto": float(prox.monto_vigente(hoy)) if prox else None},
        },
    }


def publicar_sensores(db: Session, settings, hoy: date, client: httpx.Client | None = None) -> int:
    if not settings.supervisor_token:
        return 0
    publicados = 0
    cerrar = client is None
    client = client or httpx.Client(timeout=15)
    try:
        for u in db.scalars(select(Usuario)):
            e = estado_mes(facturas_recientes(db, u.id, hoy), u.id, hoy)
            for entity_id, cuerpo in sensores(u, e, hoy).items():
                try:
                    r = client.post(f"{settings.ha_api_url}/states/{entity_id}", json=cuerpo,
                                    headers={"Authorization": f"Bearer {settings.supervisor_token}"})
                    r.raise_for_status()
                    publicados += 1
                except Exception as ex:
                    log.warning("No se pudo publicar %s: %s", entity_id, ex)
    finally:
        if cerrar:
            client.close()
    return publicados


# ---------- calendario ICS ----------


def token_de(db: Session, usuario_id: str, nuevo: bool = False) -> str:
    fila = db.get(CalendarioToken, usuario_id)
    if fila is None or nuevo:
        t = secrets.token_urlsafe(32)
        if fila is None:
            db.add(CalendarioToken(usuario_id=usuario_id, token=t))
        else:
            fila.token = t
        db.commit()
        return t
    return fila.token


def url_calendario(token: str) -> str:
    """URL interna (red de HA) del calendario. El hostname del contenedor es el del add-on."""
    return f"http://{socket.gethostname()}:{PUERTO}/calendario/{token}.ics"


def _esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _plegar(linea: str) -> str:
    """Las líneas de un ICS no pasan de 75 octetos: se parten con CRLF + espacio."""
    b = linea.encode()
    if len(b) <= 75:
        return linea
    partes, actual = [], b""
    for ch in linea:
        c = ch.encode()
        if len(actual) + len(c) > (75 if not partes else 74):
            partes.append(actual.decode())
            actual = b""
        actual += c
    partes.append(actual.decode())
    return "\r\n ".join(partes)


def _evento(uid: str, dia: date, titulo: str, descripcion: str, sello: str) -> list[str]:
    return ["BEGIN:VEVENT", f"UID:{uid}@gestion-hogar", f"DTSTAMP:{sello}",
            f"DTSTART;VALUE=DATE:{dia:%Y%m%d}", f"DTEND;VALUE=DATE:{dia + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_esc(titulo)}", f"DESCRIPTION:{_esc(descripcion)}", "TRANSP:TRANSPARENT", "END:VEVENT"]


def armar_ics(facturas: list[Factura], vencimientos: list[Vencimiento], hoy: date, ahora: datetime) -> str:
    from .tareas import fmt_monto

    sello = ahora.strftime("%Y%m%dT%H%M%SZ")
    lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Gestion del Hogar//ES", "CALSCALE:GREGORIAN",
              "X-WR-CALNAME:Vencimientos del hogar"]
    for f in sorted(facturas, key=lambda f: f.vencimiento):
        estado = "pagada" if f.pagada else f.estado(hoy)
        marca = "✓ " if f.pagada else ""
        titulo = f"{marca}{f.cuenta.proveedor}: {fmt_monto(f.monto)}"
        desc = f"{f.cuenta.nombre} · período {f.periodo} · {estado}"
        lineas += _evento(f"factura-{f.id}", f.vencimiento, titulo, desc, sello)
        if f.vencimiento_2 and f.monto_2 is not None and not f.pagada:
            lineas += _evento(f"factura-{f.id}-2", f.vencimiento_2,
                              f"2.º vto. {f.cuenta.proveedor}: {fmt_monto(f.monto_2)}", desc, sello)
    for v in vencimientos:
        cat = CATEGORIAS_VENCIMIENTO.get(v.categoria, v.categoria)
        lineas += _evento(f"vencimiento-{v.id}-{v.fecha:%Y%m%d}", v.fecha, f"Vence: {v.titulo}",
                          f"{cat}{' · ' + v.propiedad.nombre if v.propiedad else ''}{' · ' + v.notas if v.notas else ''}",
                          sello)
    lineas.append("END:VCALENDAR")
    return "\r\n".join(_plegar(x) for x in lineas) + "\r\n"


def datos_calendario(db: Session, usuario_id: str, hoy: date) -> tuple[list[Factura], list[Vencimiento]]:
    facturas = list(db.scalars(facturas_visibles(usuario_id).where(
        Factura.vencimiento >= sumar_meses(hoy, -6), Factura.vencimiento <= sumar_meses(hoy, 13))))
    vs = list(db.scalars(select(Vencimiento).where(Vencimiento.usuario_id == usuario_id,
                                                   Vencimiento.activo.is_(True))))
    return facturas, vs
