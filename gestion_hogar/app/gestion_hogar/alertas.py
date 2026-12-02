"""Alertas sobre las facturas: la que no llegó y la que subió más de lo normal.

Funciones puras (no tocan la base): reciben facturas ya cargadas.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from .indices import Serie, sumar_meses
from .models import Cuenta, Factura

# Facturas que genera la propia app: nunca "faltan" ni "suben de golpe"
ORIGENES_AUTOMATICOS = {"fijo", "contrato"}
# Las tarjetas y los alquileres cambian por motivos que no son un error: no se comparan
TIPOS_SIN_AUMENTO = {"tarjeta", "alquiler"}
MARGEN_DIAS = 3  # se avisa unos días antes de la fecha en que suele vencer
MIN_FACTURAS = 3


def _mes(periodo: str) -> int:
    return int(periodo[:4]) * 12 + int(periodo[5:7]) - 1


def _periodo(mes: int) -> str:
    return f"{mes // 12:04d}-{mes % 12 + 1:02d}"


@dataclass
class Faltante:
    cuenta: Cuenta
    ultima: Factura  # la última factura que llegó
    cadencia: int  # cada cuántos meses llega (1 mensual, 2 bimestral, 12 anual)
    periodo: str  # el período que falta
    esperada: date  # cuándo debería vencer, según la última


def cadencia(facturas: list[Factura]) -> int | None:
    """Cada cuántos meses llega la factura (mediana de los últimos saltos), o None si no hay historia."""
    meses = sorted({_mes(f.periodo) for f in facturas})
    if len(meses) < MIN_FACTURAS:
        return None
    saltos = [b - a for a, b in zip(meses, meses[1:])][-6:]
    c = round(median(saltos))
    return c if 1 <= c <= 12 else None


def faltante(cuenta: Cuenta, facturas: list[Factura], hoy: date) -> Faltante | None:
    """La factura que ya debería haber llegado y no llegó, si la hay.

    Se avisa desde unos días antes de la fecha en que suele vencer hasta que pasa un ciclo entero: después se
    asume que la cuenta se dio de baja o cambió de período.
    """
    propias = [f for f in facturas if f.origen not in ORIGENES_AUTOMATICOS]
    if not cuenta.activa:
        return None
    c = cadencia(propias)
    if c is None:
        return None
    ultima = max(propias, key=lambda f: (f.periodo, f.vencimiento))
    esperada = sumar_meses(ultima.vencimiento, c)
    if hoy < esperada - timedelta(days=MARGEN_DIAS) or hoy >= sumar_meses(esperada, c):
        return None
    return Faltante(cuenta, ultima, c, _periodo(_mes(ultima.periodo) + c), esperada)


def faltantes(facturas: list[Factura], hoy: date, excluir_cuentas: set[int] = frozenset()) -> list[Faltante]:
    por_cuenta: dict[int, list[Factura]] = defaultdict(list)
    for f in facturas:
        if f.cuenta_id not in excluir_cuentas:
            por_cuenta[f.cuenta_id].append(f)
    res = [x for fs in por_cuenta.values() if (x := faltante(fs[0].cuenta, fs, hoy))]
    return sorted(res, key=lambda x: x.esperada)


@dataclass
class Aumento:
    factura: Factura
    porcentaje: Decimal  # cuánto más que el promedio ajustado
    promedio: Decimal  # promedio de las anteriores, llevado por IPC al período de esta factura
    comparadas: int  # cuántas facturas anteriores se promediaron
    ajustado_ipc: bool


def aumento(factura: Factura, anteriores: list[Factura], ipc: Serie | None, umbral: Decimal) -> Aumento | None:
    """Compara la factura con el promedio de las 3 anteriores de la cuenta, ajustadas por inflación.

    Devuelve el aumento si supera el umbral (en %). Las facturas de un mismo período se suman.
    """
    if factura.origen in ORIGENES_AUTOMATICOS or factura.cuenta.tipo in TIPOS_SIN_AUMENTO:
        return None
    por_periodo: dict[str, Decimal] = defaultdict(Decimal)
    for f in anteriores:
        if f.periodo < factura.periodo and f.origen not in ORIGENES_AUTOMATICOS:
            por_periodo[f.periodo] += Decimal(f.monto)
    previas = sorted(por_periodo.items())[-3:]
    if len(previas) < 2:
        return None
    actual = Decimal(factura.monto) + sum(
        (Decimal(f.monto) for f in anteriores if f.periodo == factura.periodo and f.id != factura.id
         and f.origen not in ORIGENES_AUTOMATICOS), Decimal(0))
    ajustado = bool(ipc and ipc.valores)
    valores = []
    for p, v in previas:
        if ajustado:
            ref, _ = ipc.valor(date(int(factura.periodo[:4]), int(factura.periodo[5:7]), 1))
            base, _ = ipc.valor(date(int(p[:4]), int(p[5:7]), 1))
            if ref and base:
                v = v * ref / base
        valores.append(v)
    promedio = sum(valores, Decimal(0)) / len(valores)
    if promedio <= 0:
        return None
    pct = (actual / promedio - 1) * 100
    if pct < umbral:
        return None
    return Aumento(factura, pct, promedio, len(valores), ajustado)
