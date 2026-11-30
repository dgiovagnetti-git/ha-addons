"""Importación de la hoja de gastos del Excel (una fila por mes, una columna por concepto)."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Cuenta, Factura, Pago

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
IGNORAR = {"total", "subtotal"}


@dataclass
class Columna:
    nombre: str
    montos: dict[int, Decimal] = field(default_factory=dict)  # mes (1-12) -> monto

    @property
    def total(self) -> Decimal:
        return sum(self.montos.values(), Decimal(0))


def adivinar_tipo(nombre: str) -> str:
    n = nombre.lower()
    if "alquiler" in n:
        return "alquiler"
    if "exp" in n:
        return "expensas"
    if re.search(r"naranja|galicia|bbva|visa|master|amex|tarjeta", n):
        return "tarjeta"
    if re.search(r"muni|rentas|inmob|automotor|abl", n):
        return "impuesto"
    if re.search(r"ecogas|epec|agua|gas|luz|internet|claro|personal|movistar", n):
        return "servicio"
    return "otro"


def _a_decimal(v) -> Decimal | None:
    if v is None or isinstance(v, str) and not v.strip():
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d > 0 else None


def leer_hoja(contenido: bytes, hoja: str = "Gastos") -> list[Columna]:
    wb = load_workbook(io.BytesIO(contenido), data_only=True, read_only=True)
    if hoja not in wb.sheetnames:
        raise ValueError(f"No encontré la hoja '{hoja}'. Hojas: {', '.join(wb.sheetnames)}")
    filas = list(wb[hoja].iter_rows(values_only=True))
    # La fila de encabezados es la anterior a la fila de "Enero"
    idx_enero = next(
        (i for i, f in enumerate(filas) if f and isinstance(f[0], str) and f[0].strip().lower() == "enero"),
        None,
    )
    if idx_enero is None or idx_enero == 0:
        raise ValueError("No encontré la fila de 'Enero' con los encabezados arriba.")
    encabezados = filas[idx_enero - 1]
    columnas: dict[int, Columna] = {}
    for j, h in enumerate(encabezados):
        if j == 0 or not isinstance(h, str) or not h.strip() or h.strip().lower() in IGNORAR:
            continue
        columnas[j] = Columna(h.strip())
    for fila in filas[idx_enero: idx_enero + 12]:
        if not fila or not isinstance(fila[0], str) or fila[0].strip().lower() not in MESES:
            continue
        mes = MESES.index(fila[0].strip().lower()) + 1
        for j, col in columnas.items():
            if j < len(fila):
                d = _a_decimal(fila[j])
                if d is not None:
                    col.montos[mes] = d
    return [c for c in columnas.values() if c.montos]


def importar(
    session: Session,
    columnas: list[Columna],
    anio: int,
    destino: dict[str, int | None],
    reparto_id: int,
    usuario_id: str,
    dia_vencimiento: int = 10,
) -> int:
    """Crea facturas pagadas a partir de las columnas.

    destino: nombre de columna -> id de cuenta existente, o None para crear una cuenta nueva.
    Las columnas que no están en destino se ignoran. No duplica si se importa dos veces.
    """
    creadas = 0
    for col in columnas:
        if col.nombre not in destino:
            continue
        cuenta_id = destino[col.nombre]
        if cuenta_id is None:
            cuenta = session.scalar(select(Cuenta).where(Cuenta.proveedor == col.nombre))
            if cuenta is None:
                cuenta = Cuenta(proveedor=col.nombre, tipo=adivinar_tipo(col.nombre), reparto_id=reparto_id)
                session.add(cuenta)
                session.flush()
            cuenta_id = cuenta.id
        for mes, monto in sorted(col.montos.items()):
            clave = f"excel:{anio}:{col.nombre}:{mes}"
            if session.scalar(select(Factura.id).where(Factura.id_origen == clave)):
                continue
            venc = date(anio, mes, min(dia_vencimiento, 28))
            f = Factura(
                cuenta_id=cuenta_id,
                periodo=f"{anio:04d}-{mes:02d}",
                vencimiento=venc,
                monto=monto,
                origen="excel",
                id_origen=clave,
                notas="Importado del Excel",
            )
            f.pagos.append(Pago(fecha=venc, monto=monto, medio="importado", usuario_id=usuario_id))
            session.add(f)
            creadas += 1
    session.commit()
    return creadas
