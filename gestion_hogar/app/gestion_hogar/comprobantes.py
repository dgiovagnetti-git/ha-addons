"""Comprobantes de pago (Mercado Pago, homebanking, Pago Fácil…).

Se lee el texto del comprobante (PDF con texto, texto del mail o, si es una imagen, OCR con tesseract) y se busca la
factura pendiente que coincide: mismo monto y, si hay más de una, el número de cuenta, el proveedor o el vencimiento.

Formato visto (Mercado Pago, 2026-11, compartido como imagen PNG): "Comprobante de pago", "DD/mes/AAAA a las HH:MM",
el monto con los centavos en superíndice ("$ 1.234⁵⁶", que el OCR lee mal), el proveedor, "Número de cuenta",
"Vencimiento DD/mmm/AAAA", "Medio de pago" y abajo el ticket de Pago Fácil con el monto "$$$$1234,56".
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

log = logging.getLogger(__name__)

MESES = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "set": 9,
         "oct": 10, "nov": 11, "dic": 12}
IMAGENES = {".png", ".jpg", ".jpeg", ".webp"}


@dataclass
class DatosComprobante:
    texto: str
    montos: set[Decimal] = field(default_factory=set)
    numeros: set[str] = field(default_factory=set)  # tiras de 4 o más dígitos, sin ceros adelante
    fechas: list[date] = field(default_factory=list)
    mercado_pago: bool = False


def _fechas(texto: str) -> list[date]:
    res = []
    for d, m, y in re.findall(r"\b(\d{1,2})\s*/\s*([A-Za-z]{3,10}|\d{1,2})\s*/\s*(\d{4})\b", texto):
        try:
            mes = int(m) if m.isdigit() else MESES[m.lower()[:3]]
            res.append(date(int(y), mes, int(d)))
        except (KeyError, ValueError):
            continue
    return res


def leer_texto(texto: str) -> DatosComprobante:
    texto = texto or ""
    montos = set()
    for entero, cent in re.findall(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})(?!\d)", texto):
        montos.add(Decimal(f"{entero.replace('.', '')}.{cent}"))
    numeros = {n.lstrip("0") for n in re.findall(r"\d{4,}", texto) if n.lstrip("0")}
    return DatosComprobante(texto, montos, numeros, _fechas(texto), "mercado pago" in texto.lower())


def hay_ocr() -> bool:
    return shutil.which("tesseract") is not None


def ocr(datos: bytes, extension: str = ".png") -> str | None:
    """Texto de una imagen con tesseract (español). None si no está instalado o falla."""
    if not hay_ocr():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        img = Path(tmp) / f"comprobante{extension}"
        img.write_bytes(datos)
        try:
            r = subprocess.run(["tesseract", str(img), "stdout", "-l", "spa"], capture_output=True, timeout=90,
                               check=False)
        except (OSError, subprocess.TimeoutExpired):
            log.warning("Falló el OCR del comprobante", exc_info=True)
            return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def elegir_factura(pendientes: list, datos: DatosComprobante):
    """(factura, monto) si hay una sola que coincide; si no, (None, motivo)."""
    texto = _norm(datos.texto)

    def monto_de(f) -> Decimal | None:
        for m in (f.monto, f.monto_2):
            if m is not None and Decimal(m) in datos.montos:
                return Decimal(m)
        return None

    def puntaje(f) -> int:
        c = f.cuenta
        num = re.sub(r"\D", "", c.numero or "").lstrip("0")
        pts = 0
        if len(num) >= 4 and num in datos.numeros:
            pts += 2
        palabras = [p for p in re.split(r"\W+", f"{c.proveedor} {c.alias}".lower()) if len(p) >= 4]
        if any(_norm(p) in texto for p in palabras):
            pts += 1
        if f.vencimiento in datos.fechas or (f.vencimiento_2 and f.vencimiento_2 in datos.fechas):
            pts += 1
        return pts

    if not datos.montos:
        return None, "No encontré el monto en el comprobante."
    con_monto = [f for f in pendientes if monto_de(f) is not None]
    if not con_monto:
        montos = ", ".join(f"{m:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                           for m in sorted(datos.montos)[-3:])
        return None, f"Ninguna factura pendiente tiene ese monto ({montos})."
    if len(con_monto) > 1:
        puntos = sorted(((puntaje(f), f) for f in con_monto), key=lambda x: -x[0])
        if puntos[0][0] == puntos[1][0]:
            return None, "Hay más de una factura pendiente con ese monto."
        con_monto = [puntos[0][1]]
    f = con_monto[0]
    return f, monto_de(f)
