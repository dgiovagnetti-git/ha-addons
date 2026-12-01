"""Tareas diarias: generar gastos del mes, bajar índices y mandar avisos."""
from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .alquiler import monto_del_mes, proyectar
from .config import Settings
from .dolar import actualizar_dolar
from .indices import actualizar_indices, cargar_serie, sumar_meses
from .models import AvisoEnviado, Contrato, Factura, GastoFijo, Usuario

log = logging.getLogger(__name__)


def _clamp(anio: int, mes: int, dia: int) -> date:
    for d in range(dia, 27, -1):
        try:
            return date(anio, mes, d)
        except ValueError:
            continue
    return date(anio, mes, 28)


def meses_a_generar(hoy: date) -> list[tuple[int, int]]:
    """Mes actual y el siguiente, para ver lo que viene con tiempo."""
    sig = sumar_meses(hoy.replace(day=1), 1)
    return [(hoy.year, hoy.month), (sig.year, sig.month)]


def generar_gastos(session: Session, hoy: date) -> int:
    creadas = 0
    for anio, mes in meses_a_generar(hoy):
        periodo = f"{anio:04d}-{mes:02d}"
        inicio_mes = date(anio, mes, 1)
        for g in session.scalars(select(GastoFijo).where(GastoFijo.activo.is_(True))):
            if g.desde > _clamp(anio, mes, 31) or (g.hasta and g.hasta < inicio_mes):
                continue
            clave = f"fijo:{g.id}:{periodo}"
            if session.scalar(select(Factura.id).where(Factura.id_origen == clave)):
                continue
            session.add(
                Factura(
                    cuenta_id=g.cuenta_id,
                    periodo=periodo,
                    vencimiento=_clamp(anio, mes, g.dia_vencimiento),
                    monto=g.monto,
                    origen="fijo",
                    id_origen=clave,
                )
            )
            creadas += 1

        series = {}
        for c in session.scalars(select(Contrato).where(Contrato.activo.is_(True))):
            if c.indice not in series and c.indice != "FIJO":
                series[c.indice] = cargar_serie(session, c.indice)
            tramos = proyectar(
                c.fecha_inicio,
                c.duracion_meses,
                c.monto_inicial,
                c.indice,
                c.meses_actualizacion,
                series.get(c.indice),
                c.rezago_ipc,
            )
            tramo = monto_del_mes(tramos, anio, mes, c.fecha_inicio.day)
            if tramo is None:
                continue
            clave = f"contrato:{c.id}:{periodo}"
            existente = session.scalar(select(Factura).where(Factura.id_origen == clave))
            nota = f"Tramo {tramo.numero}" + (" (monto estimado: el índice todavía no salió)" if tramo.estimado else "")
            if existente:
                # Si todavía no se pagó y el índice se publicó, se corrige el monto
                if not existente.pagos and existente.monto != tramo.monto:
                    existente.monto = tramo.monto
                    existente.notas = nota
                continue
            session.add(
                Factura(
                    cuenta_id=c.cuenta_id,
                    periodo=periodo,
                    vencimiento=_clamp(anio, mes, c.dia_vencimiento),
                    monto=tramo.monto,
                    origen="contrato",
                    id_origen=clave,
                    notas=nota,
                )
            )
            creadas += 1
    session.commit()
    return creadas


def _servicios_para(factura: Factura, settings: Settings) -> set[str]:
    servicios = set()
    for parte in factura.cuenta.reparto.partes:
        u: Usuario = parte.usuario
        svc = (u.notify_service or settings.notify_service or "").strip()
        if svc:
            servicios.add(svc)
    return servicios


def enviar_notificacion(settings: Settings, servicio: str, titulo: str, mensaje: str) -> None:
    dominio, _, nombre = servicio.partition(".")
    if dominio != "notify" or not nombre:
        raise ValueError(f"Servicio de notificación inválido: {servicio}")
    if not settings.supervisor_token:
        log.info("[sin token de HA] %s: %s — %s", servicio, titulo, mensaje)
        return
    r = httpx.post(
        f"{settings.ha_api_url}/services/notify/{nombre}",
        headers={"Authorization": f"Bearer {settings.supervisor_token}"},
        json={"title": titulo, "message": mensaje},
        timeout=15,
    )
    r.raise_for_status()


def fmt_monto(x: Decimal) -> str:
    s = f"{Decimal(x):,.2f}"
    return "$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def enviar_avisos(session: Session, settings: Settings, hoy: date) -> int:
    enviados = 0
    pendientes = session.scalars(select(Factura).where(Factura.vencimiento >= sumar_meses(hoy, -2)))
    for f in pendientes:
        if f.pagada:
            continue
        venc = f.proximo_vencimiento(hoy)
        dias = (venc - hoy).days
        if dias in settings.dias_aviso:
            clave = f"{dias}d:{venc.isoformat()}"
        elif dias == 0:
            clave = f"hoy:{venc.isoformat()}"
        else:
            continue
        if session.get(AvisoEnviado, (f.id, clave)):
            continue
        cuando = "hoy" if dias == 0 else ("mañana" if dias == 1 else f"en {dias} días")
        titulo = f"Vence {cuando}: {f.cuenta.proveedor}"
        mensaje = f"{f.cuenta.nombre} — {fmt_monto(f.monto_vigente(hoy))}, vence el {venc:%d/%m}."
        ok = True
        for svc in _servicios_para(f, settings):
            try:
                enviar_notificacion(settings, svc, titulo, mensaje)
            except Exception as e:
                ok = False
                log.warning("No se pudo avisar por %s: %s", svc, e)
        if ok:
            session.add(AvisoEnviado(factura_id=f.id, clave=clave))
            enviados += 1
    session.commit()
    return enviados


def correr_tareas(session_factory, settings: Settings) -> dict:
    hoy = datetime.now(settings.tz).date()
    res: dict = {}
    with session_factory() as s:
        res["indices"] = actualizar_indices(s)
        res["dolar"] = actualizar_dolar(s)
        from .correo import leer_todas  # import tardío: correo usa funciones de este módulo

        res["correo"] = leer_todas(s, settings, hoy)
        res["gastos_generados"] = generar_gastos(s, hoy)
        res["avisos"] = enviar_avisos(s, settings, hoy)
    log.info("Tareas diarias: %s", res)
    return res
