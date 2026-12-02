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
from .models import AvisoEnviado, AvisoUsuario, Contrato, Cuenta, Factura, GastoFijo, Usuario, Vencimiento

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
        elif dias == -1:
            clave = f"vencida:{venc.isoformat()}"
        else:
            continue
        if session.get(AvisoEnviado, (f.id, clave)):
            continue
        if dias < 0:
            titulo = f"Venció ayer sin pagar: {f.cuenta.proveedor}"
        else:
            cuando = "hoy" if dias == 0 else ("mañana" if dias == 1 else f"en {dias} días")
            titulo = f"Vence {cuando}: {f.cuenta.proveedor}"
        mensaje = f"{f.cuenta.nombre} — {fmt_monto(f.monto_vigente(hoy))}, vence el {venc:%d/%m}."
        enviados += _avisar_factura(session, settings, f, clave, titulo, mensaje)
    session.commit()
    return enviados


def _avisar_factura(session: Session, settings: Settings, f: Factura, clave: str, titulo: str, mensaje: str) -> int:
    """Manda el aviso a todas las personas del reparto y lo anota. 1 si salió (o no había a quién), 0 si falló."""
    ok = True
    for svc in _servicios_para(f, settings):
        try:
            enviar_notificacion(settings, svc, titulo, mensaje)
        except Exception as e:
            ok = False
            log.warning("No se pudo avisar por %s: %s", svc, e)
    if ok:
        session.add(AvisoEnviado(factura_id=f.id, clave=clave))
    return int(ok)


def _avisar_usuario(session: Session, settings: Settings, u: Usuario, clave: str, titulo: str, mensaje: str) -> int:
    if session.get(AvisoUsuario, (u.id, clave)):
        return 0
    svc = (u.notify_service or settings.notify_service or "").strip()
    if svc:
        try:
            enviar_notificacion(settings, svc, titulo, mensaje)
        except Exception as e:
            log.warning("No se pudo avisar por %s: %s", svc, e)
            return 0
    session.add(AvisoUsuario(usuario_id=u.id, clave=clave))
    return 1


def facturas_para_alertas(session: Session, hoy: date) -> list[Factura]:
    """Facturas de los últimos 26 meses (alcanza para ver la cadencia de las anuales)."""
    return list(session.scalars(select(Factura).join(Cuenta).where(
        Factura.vencimiento >= sumar_meses(hoy, -26), Cuenta.activa.is_(True))))


def avisar_faltantes(session: Session, settings: Settings, hoy: date, facturas: list[Factura] | None = None) -> int:
    from .alertas import faltantes

    enviados = 0
    for x in faltantes(facturas if facturas is not None else facturas_para_alertas(session, hoy), hoy):
        clave = f"falta:{x.periodo}"
        if session.get(AvisoEnviado, (x.ultima.id, clave)):
            continue
        titulo = f"No llegó la factura: {x.cuenta.proveedor}"
        mensaje = (f"{x.cuenta.nombre} — falta la de {x.periodo}; suele vencer alrededor del {x.esperada:%d/%m}. "
                   "Revisá el mail o el portal.")
        enviados += _avisar_factura(session, settings, x.ultima, clave, titulo, mensaje)
    session.commit()
    return enviados


def avisar_aumentos(session: Session, settings: Settings, hoy: date, facturas: list[Factura] | None = None) -> int:
    """Facturas cargadas en los últimos 10 días que suben más que el umbral sobre las anteriores."""
    from collections import defaultdict
    from datetime import timedelta

    from .alertas import aumento
    from .indices import cargar_serie

    facturas = facturas if facturas is not None else facturas_para_alertas(session, hoy)
    por_cuenta: dict[int, list[Factura]] = defaultdict(list)
    for f in facturas:
        por_cuenta[f.cuenta_id].append(f)
    ipc = cargar_serie(session, "IPC")
    limite = datetime.combine(hoy - timedelta(days=10), datetime.min.time())
    enviados = 0
    for f in facturas:
        if f.creada is None or f.creada < limite or session.get(AvisoEnviado, (f.id, "aumento")):
            continue
        a = aumento(f, por_cuenta[f.cuenta_id], ipc, Decimal(settings.umbral_aumento))
        if a is None:
            continue
        titulo = f"Subió mucho: {f.cuenta.proveedor}"
        mensaje = (f"{f.cuenta.nombre} {f.periodo}: {fmt_monto(f.monto)}, {a.porcentaje:.0f} % más que el promedio "
                   f"de las anteriores{' ajustado por inflación' if a.ajustado_ipc else ''} "
                   f"({fmt_monto(a.promedio)}).")
        enviados += _avisar_factura(session, settings, f, "aumento", titulo, mensaje)
    session.commit()
    return enviados


def avisar_vencimientos(session: Session, settings: Settings, hoy: date) -> int:
    from .vencimientos import clave_aviso

    enviados = 0
    for v in session.scalars(select(Vencimiento).where(Vencimiento.activo.is_(True))):
        clave = clave_aviso(v, hoy)
        if clave is None:
            continue
        dias = (v.fecha - hoy).days
        cuando = "hoy" if dias == 0 else ("ayer" if dias < 0 else f"en {dias} días")
        titulo = f"{'Venció' if dias < 0 else 'Vence'} {cuando}: {v.titulo}"
        mensaje = f"{v.titulo} — {'venció' if dias < 0 else 'vence'} el {v.fecha:%d/%m/%Y}. Renovalo en Vencimientos."
        u = session.get(Usuario, v.usuario_id)
        if u:
            enviados += _avisar_usuario(session, settings, u, clave, titulo, mensaje)
    session.commit()
    return enviados


def resumen_mensual(session: Session, settings: Settings, hoy: date) -> int:
    """Del 1 al 3 de cada mes, un aviso con el cierre del mes anterior (una vez por usuario)."""
    if hoy.day > 3:
        return 0
    from .indices import cargar_serie
    from .mes import cerrar, facturas_para_cierre, presupuestos_de, texto_resumen
    from .resumen_cuenta import periodo_de

    periodo = periodo_de(sumar_meses(hoy.replace(day=1), -1))
    ipc = cargar_serie(session, "IPC")
    enviados = 0
    for u in session.scalars(select(Usuario)):
        c = cerrar(facturas_para_cierre(session, u.id, periodo), u.id, periodo, hoy, ipc, presupuestos_de(session, u.id))
        if not c.total.mi_parte:
            continue
        enviados += _avisar_usuario(session, settings, u, f"mes:{periodo}", f"Cierre de {c.nombre}", texto_resumen(c))
    session.commit()
    return enviados


def actualizar_sensores(session: Session, settings: Settings, hoy: date | None = None) -> int | str:
    from .ha import publicar_sensores

    try:
        return publicar_sensores(session, settings, hoy or datetime.now(settings.tz).date())
    except Exception as e:
        log.warning("No se pudieron publicar los sensores: %s", e)
        return f"error: {e}"


def sensores_cada_hora(session_factory, settings: Settings) -> None:
    with session_factory() as s:
        actualizar_sensores(s, settings)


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
        for nombre, fn in (("faltantes", avisar_faltantes), ("aumentos", avisar_aumentos),
                           ("vencimientos", avisar_vencimientos), ("resumen_mes", resumen_mensual)):
            try:
                res[nombre] = fn(s, settings, hoy)
            except Exception as e:  # una alerta rota no frena las demás
                s.rollback()
                log.exception("Falló %s", nombre)
                res[nombre] = f"error: {e}"
        res["sensores"] = actualizar_sensores(s, settings, hoy)
    log.info("Tareas diarias: %s", res)
    return res
