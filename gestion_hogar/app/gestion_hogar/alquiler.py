"""Proyección de un contrato de alquiler actualizado por ICL o IPC."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .indices import Serie, primer_dia, sumar_meses


@dataclass
class Tramo:
    numero: int
    desde: date
    hasta: date
    monto: Decimal
    factor: Decimal | None  # None en el primer tramo
    estimado: bool
    detalle: str


def _redondear(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def factor_icl(serie: Serie, inicio_anterior: date, inicio: date) -> tuple[Decimal | None, bool, str]:
    v0, e0 = serie.valor(inicio_anterior)
    v1, e1 = serie.valor(inicio)
    if v0 is None or v1 is None or v0 == 0:
        return None, False, "faltan datos del ICL"
    return v1 / v0, e0 or e1, f"ICL {inicio:%d/%m/%Y} ({v1:.4f}) / ICL {inicio_anterior:%d/%m/%Y} ({v0:.4f})"


def factor_ipc(serie: Serie, inicio: date, meses: int, rezago: int) -> tuple[Decimal | None, bool, str]:
    fin = primer_dia(sumar_meses(primer_dia(inicio), -rezago))
    base = primer_dia(sumar_meses(fin, -meses))
    v0, e0 = serie.valor(base)
    v1, e1 = serie.valor(fin)
    if v0 is None or v1 is None or v0 == 0:
        return None, False, "faltan datos del IPC"
    return v1 / v0, e0 or e1, f"IPC {fin:%m/%Y} ({v1:.2f}) / IPC {base:%m/%Y} ({v0:.2f})"


def proyectar(
    fecha_inicio: date,
    duracion_meses: int,
    monto_inicial: Decimal,
    indice: str,
    meses_actualizacion: int,
    serie: Serie | None,
    rezago_ipc: int = 1,
) -> list[Tramo]:
    """Devuelve los tramos del contrato con el monto de cada uno.

    - ICL: monto = monto anterior × ICL(inicio del tramo) / ICL(inicio del tramo anterior).
    - IPC: monto = monto anterior × IPC(mes fin) / IPC(mes fin − meses_actualizacion), donde
      mes fin = mes del inicio del tramo − rezago_ipc.
    Los valores que todavía no se publicaron se estiman con la variación reciente (estimado=True).
    """
    fin_contrato = sumar_meses(fecha_inicio, duracion_meses)
    tramos: list[Tramo] = []
    monto = Decimal(monto_inicial)
    estimado_acum = False
    n = 0
    inicio = fecha_inicio
    while inicio < fin_contrato:
        siguiente = sumar_meses(fecha_inicio, (n + 1) * meses_actualizacion)
        hasta = min(siguiente, fin_contrato) - timedelta(days=1)
        if n == 0:
            tramos.append(Tramo(1, inicio, hasta, _redondear(monto), None, False, "monto inicial"))
        else:
            anterior = sumar_meses(fecha_inicio, (n - 1) * meses_actualizacion)
            if indice == "FIJO" or serie is None:
                factor, est, det = Decimal(1), False, "sin actualización"
            elif indice == "ICL":
                factor, est, det = factor_icl(serie, anterior, inicio)
            else:
                factor, est, det = factor_ipc(serie, inicio, meses_actualizacion, rezago_ipc)
            if factor is None:
                tramos.append(Tramo(n + 1, inicio, hasta, _redondear(monto), None, True, det))
                estimado_acum = True
            else:
                monto = monto * factor
                estimado_acum = estimado_acum or est
                tramos.append(Tramo(n + 1, inicio, hasta, _redondear(monto), factor, estimado_acum, det))
        n += 1
        inicio = siguiente
    return tramos


def monto_del_mes(tramos: list[Tramo], anio: int, mes: int, dia: int) -> Tramo | None:
    """Tramo vigente para el alquiler de ese mes (se toma el día de inicio del contrato)."""
    f = date(anio, mes, min(dia, 28))
    for t in tramos:
        if t.desde <= f <= t.hasta:
            return t
    return None
