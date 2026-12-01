"""Resumen de una cuenta: lo que se pagó mes a mes, totales por año, variaciones y pendientes.

Funciones puras sobre las facturas de una cuenta (no tocan la base), para la página /cuentas/{id}.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .indices import Serie, sumar_meses
from .models import Factura


def importe(f: Factura, hoy: date) -> Decimal:
    """Lo que costó la factura: lo pagado si está pagada (incluye recargos), si no lo que hay que pagar hoy."""
    return f.pagado if f.pagada else f.monto_vigente(hoy)


def fecha_periodo(periodo: str) -> date:
    return date(int(periodo[:4]), int(periodo[5:7]), 1)


def periodo_de(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def pagada_tarde(f: Factura) -> bool:
    if not f.pagada or not f.pagos:
        return False
    limite = f.vencimiento_2 or f.vencimiento
    return max(p.fecha for p in f.pagos) > limite


@dataclass
class Anio:
    anio: int
    total: Decimal = Decimal(0)
    mi_parte: Decimal = Decimal(0)
    meses: int = 0

    @property
    def promedio(self) -> Decimal:
        return self.total / self.meses if self.meses else Decimal(0)


@dataclass
class Resumen:
    mensual: list[tuple[str, Decimal]] = field(default_factory=list)  # (AAAA-MM, total del mes), en orden
    real: list[tuple[str, Decimal]] = field(default_factory=list)  # mismo total en pesos de hoy (IPC)
    anios: list[Anio] = field(default_factory=list)  # del más nuevo al más viejo
    ultimo: tuple[str, Decimal] | None = None
    anterior: tuple[str, Decimal] | None = None
    variacion: Decimal | None = None  # % último vs anterior
    interanual: Decimal | None = None  # % de un mes vs el mismo mes del año anterior
    interanual_periodo: str | None = None  # el mes que se compara (el último con IPC publicado, si hay)
    ipc_interanual: Decimal | None = None  # inflación del mismo período
    promedio_12: Decimal | None = None
    total_12: Decimal = Decimal(0)
    anio_actual: Anio | None = None
    anio_anterior_mismo_periodo: Decimal | None = None  # año anterior, enero hasta el mismo mes
    pendiente: Decimal = Decimal(0)
    abiertas: list[Factura] = field(default_factory=list)
    pagadas_tarde: int = 0
    pagadas: int = 0
    sin_factura_adjunta: int = 0
    sin_comprobante: int = 0


def _pct(a: Decimal, b: Decimal) -> Decimal | None:
    return (a / b - 1) * 100 if b else None


def resumir(facturas: list[Factura], hoy: date, porcentaje: Decimal, ipc: Serie | None = None) -> Resumen:
    r = Resumen()
    por_mes: dict[str, Decimal] = defaultdict(Decimal)
    anios: dict[int, Anio] = {}
    for f in facturas:
        v = importe(f, hoy)
        por_mes[f.periodo] += v
        a = anios.setdefault(int(f.periodo[:4]), Anio(int(f.periodo[:4])))
        a.total += v
        a.mi_parte += v * porcentaje / 100
        if f.pagada:
            r.pagadas += 1
            r.pagadas_tarde += pagada_tarde(f)
            if not any(p.comprobante for p in f.pagos):
                r.sin_comprobante += 1
        else:
            r.abiertas.append(f)
            r.pendiente += f.monto_vigente(hoy) - f.pagado
        if not f.archivo:
            r.sin_factura_adjunta += 1
    for p in por_mes:
        anios[int(p[:4])].meses += 1
    r.mensual = sorted(por_mes.items())
    r.anios = sorted(anios.values(), key=lambda a: a.anio, reverse=True)
    r.abiertas.sort(key=lambda f: f.proximo_vencimiento(hoy))
    if not r.mensual:
        return r

    r.ultimo = r.mensual[-1]
    if len(r.mensual) > 1:
        r.anterior = r.mensual[-2]
        r.variacion = _pct(r.ultimo[1], r.anterior[1])
    def un_anio_antes(p: str) -> str:
        return periodo_de(sumar_meses(fecha_periodo(p), -12))

    # Interanual: el mes más nuevo que tenga factura un año antes; si hay IPC, el más nuevo con IPC de los dos
    # meses (el IPC sale con ~1,5 meses de atraso, así se compara contra la inflación del mismo período).
    candidatos = [p for p, _ in reversed(r.mensual) if un_anio_antes(p) in por_mes]
    con_ipc = []
    if ipc is not None and ipc.valores:
        con_ipc = [p for p in candidatos if ipc.exacto_o_anterior(fecha_periodo(p), 0)
                   and ipc.exacto_o_anterior(fecha_periodo(un_anio_antes(p)), 0)]
    if con_ipc or candidatos:
        p = (con_ipc or candidatos)[0]
        r.interanual_periodo = p
        r.interanual = _pct(por_mes[p], por_mes[un_anio_antes(p)])
        if con_ipc:
            r.ipc_interanual = _pct(ipc.exacto_o_anterior(fecha_periodo(p), 0),
                                    ipc.exacto_o_anterior(fecha_periodo(un_anio_antes(p)), 0))

    # Últimos 12 meses contando el actual
    desde = periodo_de(sumar_meses(hoy.replace(day=1), -11))
    ventana = [(p, v) for p, v in r.mensual if desde <= p <= periodo_de(hoy)]
    r.total_12 = sum((v for _, v in ventana), Decimal(0))
    if ventana:
        r.promedio_12 = r.total_12 / len(ventana)

    r.anio_actual = anios.get(hoy.year)
    tope = f"{hoy.year - 1:04d}-{hoy.month:02d}"
    previo = [v for p, v in r.mensual if p.startswith(f"{hoy.year - 1:04d}-") and p <= tope]
    if previo:
        r.anio_anterior_mismo_periodo = sum(previo, Decimal(0))

    if ipc is not None and ipc.valores:
        ultimo_ipc, ultima_fecha = ipc.valores[-1], ipc.fechas[-1]
        for p, v in r.mensual:
            f = fecha_periodo(p)
            i = ipc.exacto_o_anterior(f, 0)
            if i:
                r.real.append((p, v * ultimo_ipc / i))
            elif f > ultima_fecha:  # todavía no salió el IPC de ese mes: ya está en pesos de hoy
                r.real.append((p, v))
    return r
