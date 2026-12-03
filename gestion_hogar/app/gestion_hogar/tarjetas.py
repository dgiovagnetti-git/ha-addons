"""Lectores de los mails de resumen de tarjeta de crédito.

Funciones puras: reciben remitente, asunto y cuerpo en texto plano y devuelven el vencimiento y los
montos, o None si el mail no es un resumen. Las usa la carga manual ("pegar el mail") y las va a usar
la lectura de mail por IMAP.

Formatos vistos (2026-11):
- Galicia Visa: "Vencimiento: 04 Dic 26", "Saldo en pesos: 1.234,56", "Saldo en dólares: 12,34",
  "Pago mínimo en pesos: 123,00". Desde 2026-12: "Vencimiento: 04/12/2026", "Total en pesos: 1.234,56",
  "Total en dólares: 12,34", "Pago mínimo: 123,00".
- BBVA Visa: tabla "Fecha de vencimiento | 11-11-2026", "Saldo en pesos | ...", "Saldo en dólares | ...",
  "Pago mínimo | ...".
- Naranja X: "Tu total a pagar es de: $ 1.234,56", "Tu resumen vence el 10/DIC/2026" (también en el asunto).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

MESES_CORTOS = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
}
_NUM = r"\d[\d.]*,\d{2}"


@dataclass
class ResumenTarjeta:
    emisor: str  # galicia | bbva | naranja
    vencimiento: date
    total_ars: Decimal
    total_usd: Decimal = Decimal(0)
    minimo: Decimal | None = None


def _dec(txt: str) -> Decimal:
    return Decimal(txt.replace(".", "").replace(",", "."))


def _buscar(patron: str, texto: str) -> Decimal | None:
    m = re.search(patron, texto, re.IGNORECASE)
    return _dec(m.group(1)) if m else None


def _anio(y: str) -> int:
    n = int(y)
    return n + 2000 if n < 100 else n


def _fecha_texto(d: str, mes: str, y: str) -> date:
    return date(_anio(y), MESES_CORTOS[mes.lower()[:3]], int(d))


def leer_galicia(texto: str) -> ResumenTarjeta | None:
    m = re.search(r"Vencimiento:\s*(\d{1,2})\s+([A-Za-z]{3})\w*\s+(\d{2,4})", texto)
    num = re.search(r"Vencimiento:\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", texto)  # formato de 2026-12
    total = _buscar(rf"(?:Saldo|Total) en pesos:\s*\$?\s*({_NUM})", texto)
    if not (m or num) or total is None:
        return None
    venc = _fecha_texto(*m.groups()) if m else date(_anio(num.group(3)), int(num.group(2)), int(num.group(1)))
    return ResumenTarjeta(
        "galicia", venc, total,
        _buscar(rf"(?:Saldo|Total) en d[oó]lares:\s*(?:U\$S|US\$)?\s*({_NUM})", texto) or Decimal(0),
        _buscar(rf"Pago m[ií]nimo(?: en pesos)?:\s*\$?\s*({_NUM})", texto),
    )


def leer_bbva(texto: str) -> ResumenTarjeta | None:
    m = re.search(r"Fecha de vencimiento\s*\|?\s*(\d{2})[-/](\d{2})[-/](\d{4})", texto, re.IGNORECASE)
    total = _buscar(rf"Saldo en pesos\s*\|?\s*\$?\s*({_NUM})", texto)
    if not m or total is None:
        return None
    d, mth, y = map(int, m.groups())
    return ResumenTarjeta(
        "bbva", date(y, mth, d), total,
        _buscar(rf"Saldo en d[oó]lares\s*\|?\s*({_NUM})", texto) or Decimal(0),
        _buscar(rf"Pago m[ií]nimo\s*\|?\s*\$?\s*({_NUM})", texto),
    )


def leer_naranja(texto: str) -> ResumenTarjeta | None:
    m = re.search(r"vence el\s*(\d{1,2})/([A-Za-z]{3})/(\d{4})", texto, re.IGNORECASE) or re.search(
        r"Vto\.?\s*(\d{1,2})/([A-Za-z]{3})/(\d{4})", texto, re.IGNORECASE
    )
    total = _buscar(rf"total a pagar es de:?\s*\$?\s*({_NUM})", texto)
    if not m or total is None:
        return None
    return ResumenTarjeta(
        "naranja", _fecha_texto(*m.groups()), total, Decimal(0),
        _buscar(rf"menor entrega:?\s*\$?\s*({_NUM})", texto),
    )


LECTORES = {"galicia": leer_galicia, "bbva": leer_bbva, "naranja": leer_naranja}

# Remitente → emisor. Para Naranja, el que lee el mail tiene que filtrar además por destinatario original:
# a la casilla pueden llegar resúmenes de tarjetas de otra titular.
REMITENTES = {
    "mensajesgalicia.com.ar": "galicia",
    "bancogalicia.com.ar": "galicia",
    "bbva.com.ar": "bbva",
    "naranjax.com": "naranja",
}


def emisor_de(remitente: str) -> str | None:
    r = remitente.lower()
    return next((e for dominio, e in REMITENTES.items() if r.endswith(dominio) or f"@{dominio}" in r
                 or f".{dominio}" in r), None)


def leer(texto: str, asunto: str = "", remitente: str = "", emisor: str | None = None) -> ResumenTarjeta | None:
    """Lee un resumen. Si no se sabe el emisor, prueba los tres lectores."""
    completo = f"{asunto}\n{texto}"
    emisor = emisor or (emisor_de(remitente) if remitente else None)
    if emisor:
        return LECTORES[emisor](completo)
    for fn in LECTORES.values():
        r = fn(completo)
        if r:
            return r
    return None
