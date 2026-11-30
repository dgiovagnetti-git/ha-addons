"""Índices de actualización de alquileres: ICL (BCRA) e IPC (INDEC vía datos.gob.ar).

Fuentes (verificadas el 2026-11-30, sin clave):
- ICL: https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/40  (diario)
- IPC: https://apis.datos.gob.ar/series/api/series/?ids=148.3_INIVELNAL_DICI_M_26  (mensual)
"""
from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import IndiceValor

log = logging.getLogger(__name__)

BCRA_URL = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/40"
IPC_URL = "https://apis.datos.gob.ar/series/api/series/"
IPC_SERIE = "148.3_INIVELNAL_DICI_M_26"
ICL_INICIO = date(2020, 7, 1)


def primer_dia(d: date) -> date:
    return d.replace(day=1)


def sumar_meses(d: date, meses: int) -> date:
    m = d.month - 1 + meses
    y = d.year + m // 12
    m = m % 12 + 1
    # día seguro para meses cortos
    dias = [31, 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return date(y, m, min(d.day, dias[m - 1]))


@dataclass
class Serie:
    """Serie de un índice, ordenada por fecha. Pura: no toca la base."""

    indice: str
    fechas: list[date]
    valores: list[Decimal]

    @classmethod
    def desde_pares(cls, indice: str, pares: list[tuple[date, Decimal]]) -> "Serie":
        pares = sorted(pares)
        return cls(indice, [p[0] for p in pares], [Decimal(p[1]) for p in pares])

    @property
    def ultima_fecha(self) -> date | None:
        return self.fechas[-1] if self.fechas else None

    def exacto_o_anterior(self, f: date, tolerancia_dias: int) -> Decimal | None:
        """Valor en la fecha f o en la anterior más cercana, si está dentro de la tolerancia."""
        i = bisect.bisect_right(self.fechas, f) - 1
        if i < 0:
            return None
        if (f - self.fechas[i]).days > tolerancia_dias:
            return None
        return self.valores[i]

    def tasa_mensual_reciente(self, meses: int = 3) -> Decimal:
        """Variación mensual promedio de los últimos meses, para estimar valores que todavía no salieron."""
        if len(self.fechas) < 2:
            return Decimal(0)
        fin_f, fin_v = self.fechas[-1], self.valores[-1]
        objetivo = fin_f - timedelta(days=30 * meses)
        i = max(bisect.bisect_left(self.fechas, objetivo), 0)
        ini_f, ini_v = self.fechas[i], self.valores[i]
        dias = (fin_f - ini_f).days
        if dias <= 0 or ini_v == 0:
            return Decimal(0)
        ratio = float(fin_v / ini_v)
        return Decimal(str(ratio ** (30.4375 / dias) - 1))

    def valor(self, f: date) -> tuple[Decimal | None, bool]:
        """(valor, estimado). Si la fecha es posterior al último dato, extrapola con la tasa reciente."""
        tolerancia = 7 if self.indice == "ICL" else 0
        if self.indice == "IPC":
            f = primer_dia(f)
        v = self.exacto_o_anterior(f, tolerancia)
        if v is not None:
            return v, False
        ult = self.ultima_fecha
        if ult is None or f < ult:
            return None, False
        meses = Decimal((f - ult).days) / Decimal("30.4375")
        tasa = self.tasa_mensual_reciente()
        est = self.valores[-1] * Decimal(str((1 + float(tasa)) ** float(meses)))
        return est, True


def cargar_serie(session: Session, indice: str) -> Serie:
    filas = session.execute(
        select(IndiceValor.fecha, IndiceValor.valor).where(IndiceValor.indice == indice)
    ).all()
    return Serie.desde_pares(indice, [(f, v) for f, v in filas])


def _guardar(session: Session, indice: str, pares: list[tuple[date, Decimal]]) -> int:
    nuevos = 0
    for f, v in pares:
        existente = session.get(IndiceValor, (indice, f))
        if existente is None:
            session.add(IndiceValor(indice=indice, fecha=f, valor=v))
            nuevos += 1
        elif existente.valor != v:
            existente.valor = v
    session.commit()
    return nuevos


def actualizar_icl(session: Session, client: httpx.Client) -> int:
    ultima = session.scalar(select(func.max(IndiceValor.fecha)).where(IndiceValor.indice == "ICL"))
    desde = (ultima - timedelta(days=10)) if ultima else ICL_INICIO
    hasta = date.today()
    pares: list[tuple[date, Decimal]] = []
    offset = 0
    while True:
        r = client.get(
            BCRA_URL,
            params={"desde": desde.isoformat(), "hasta": hasta.isoformat(), "limit": 1000, "offset": offset},
        )
        r.raise_for_status()
        data = r.json()
        detalle = data["results"][0]["detalle"] if data.get("results") else []
        pares += [(date.fromisoformat(x["fecha"]), Decimal(str(x["valor"]))) for x in detalle]
        total = data.get("metadata", {}).get("resultset", {}).get("count", 0)
        offset += 1000
        if offset >= total or not detalle:
            break
    return _guardar(session, "ICL", pares)


def actualizar_ipc(session: Session, client: httpx.Client) -> int:
    r = client.get(IPC_URL, params={"ids": IPC_SERIE, "start_date": "2016-12-01", "limit": 1000, "format": "json"})
    r.raise_for_status()
    pares = [
        (date.fromisoformat(f), Decimal(str(v))) for f, v in r.json()["data"] if v is not None
    ]
    return _guardar(session, "IPC", pares)


def actualizar_indices(session: Session) -> dict[str, str]:
    resultado: dict[str, str] = {}
    with httpx.Client(timeout=30) as client:
        for nombre, fn in (("ICL", actualizar_icl), ("IPC", actualizar_ipc)):
            try:
                resultado[nombre] = f"{fn(session, client)} valores nuevos"
            except Exception as e:  # no frena las otras tareas
                session.rollback()
                log.warning("No se pudo actualizar %s: %s", nombre, e)
                resultado[nombre] = f"error: {e}"
    return resultado
