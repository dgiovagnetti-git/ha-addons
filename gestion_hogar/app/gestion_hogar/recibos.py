"""Lectura de recibos de sueldo en PDF (con texto, sin OCR).

Probado con los dos formatos de recibo digital de un mismo empleador (el viejo con columnas
PAGOS / DEDUCCIONES y el nuevo con UNIDAD / BASE / MONTO). La lectura se basa en las líneas de
conceptos, que empiezan con un código de 4 caracteres (ej. "0100", "/321", "/4T2"):

- Haberes: cualquier código que no sea deducción.
- Deducciones: aportes ("/3xx"), impuesto a las ganancias ("/4xx") y otros descuentos ("06xx").
- Un monto con "-" al final es negativo (ej. Ganancias devuelta).

El neto calculado (haberes − deducciones) se compara con el neto impreso para detectar errores.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}

_NUM = r"\d[\d.]*,\d+-?"
RE_NUM = re.compile(rf"^{_NUM}$")
RE_CONCEPTO = re.compile(r"^([0-9/][0-9A-Z]{3})\s+(.+)$")
RE_PERIODO = re.compile(r"\b(" + "|".join(MESES) + r")\s*(\d{4})\b", re.IGNORECASE)
RE_SAC = re.compile(r"\bSAC\s*([12])\s*/\s*(\d{4})\b", re.IGNORECASE)
RE_FECHA = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\b")
RE_NETO = re.compile(rf"(?:NETO PAGADO|SUELDO NETO)\s*\$?\s*({_NUM})")


class ReciboIlegible(ValueError):
    pass


def a_decimal(txt: str) -> Decimal:
    """'1.234,56' → 1234.56; '65.936,16-' → -65936.16; tolera '4366.112,38'."""
    neg = txt.endswith("-")
    t = txt.rstrip("-").replace(".", "").replace(",", ".")
    v = Decimal(t)
    return -v if neg else v


def clase_de(codigo: str) -> str:
    if codigo.startswith("/3"):
        return "aporte"
    if codigo.startswith("/4"):
        return "ganancias"
    if codigo.startswith("06"):
        return "descuento"
    return "haber"


@dataclass
class Concepto:
    codigo: str
    descripcion: str
    monto: Decimal
    cantidad: Decimal | None = None
    base: Decimal | None = None

    @property
    def clase(self) -> str:
        return clase_de(self.codigo)


@dataclass
class Recibo:
    periodo: str  # AAAA-MM (SAC 1 → junio, SAC 2 → diciembre)
    tipo: str  # mensual | sac
    fecha_pago: date | None
    conceptos: list[Concepto] = field(default_factory=list)
    neto_impreso: Decimal | None = None

    def total(self, *clases: str) -> Decimal:
        return sum((c.monto for c in self.conceptos if c.clase in clases), Decimal(0))

    @property
    def haberes(self) -> Decimal:
        return self.total("haber")

    @property
    def deducciones(self) -> Decimal:
        return self.total("aporte", "ganancias", "descuento")

    @property
    def aportes(self) -> Decimal:
        return self.total("aporte")

    @property
    def ganancias(self) -> Decimal:
        return self.total("ganancias")

    @property
    def neto(self) -> Decimal:
        return self.haberes - self.deducciones

    @property
    def cuadra(self) -> bool:
        return self.neto_impreso is None or abs(self.neto - self.neto_impreso) <= Decimal("0.05")


def _concepto(linea: str) -> Concepto | None:
    m = RE_CONCEPTO.match(linea.strip())
    if not m:
        return None
    codigo, resto = m.groups()
    tokens = resto.split()
    nums: list[str] = []
    while tokens and RE_NUM.match(tokens[-1]):
        nums.insert(0, tokens.pop())
    # Unidad suelta ("%") entre la descripción y los números
    while tokens and tokens[-1] == "%":
        tokens.pop()
    if not nums or not tokens:
        return None
    monto = a_decimal(nums[-1])
    previos = [a_decimal(n) for n in nums[:-1]]
    cantidad = previos[0] if previos else None
    base = previos[1] if len(previos) > 1 else None
    return Concepto(codigo, " ".join(tokens), monto, cantidad, base)


def leer_texto(texto: str) -> Recibo:
    lineas = [ln for ln in texto.splitlines() if ln.strip()]
    cabecera = "\n".join(lineas[:12])

    sac = RE_SAC.search(cabecera)
    if sac:
        semestre, anio = int(sac.group(1)), int(sac.group(2))
        periodo, tipo = f"{anio:04d}-{6 if semestre == 1 else 12:02d}", "sac"
    else:
        m = RE_PERIODO.search(cabecera)
        if not m:
            raise ReciboIlegible("No encontré el período liquidado.")
        periodo, tipo = f"{int(m.group(2)):04d}-{MESES[m.group(1).lower()]:02d}", "mensual"

    # Fecha de pago, en la línea de valores debajo del encabezado que la nombra.
    # Formato viejo: "FECHA DE PAGO" es la primera fecha. Nuevo: "F. PAGO" va después de la de ingreso.
    fecha_pago = None
    for i, ln in enumerate(lineas[:12]):
        u = ln.upper()
        if i + 1 >= len(lineas) or ("FECHA DE PAGO" not in u and "F. PAGO" not in u):
            continue
        fechas = RE_FECHA.findall(lineas[i + 1])
        if fechas:
            d, mth, y = map(int, fechas[0] if "FECHA DE PAGO" in u else fechas[-1])
            fecha_pago = date(y, mth, d)
            break

    recibo = Recibo(periodo=periodo, tipo=tipo, fecha_pago=fecha_pago)
    en_conceptos = False
    for ln in lineas:
        u = ln.upper()
        if u.startswith("CÓDIGO") or u.startswith("CODIGO"):
            en_conceptos = True
            continue
        if not en_conceptos:
            continue
        c = _concepto(ln)
        if c:
            recibo.conceptos.append(c)
        elif recibo.conceptos and ("TOTALES" in u or "COMPOSICION" in u or "COMPOSICIÓN" in u):
            en_conceptos = False

    if not recibo.conceptos:
        raise ReciboIlegible("No encontré conceptos en el recibo.")
    n = RE_NETO.search(texto)
    if n:
        recibo.neto_impreso = a_decimal(n.group(1))
    return recibo


def leer_pdf(ruta_o_bytes) -> Recibo:
    import io

    import pdfplumber

    fuente = io.BytesIO(ruta_o_bytes) if isinstance(ruta_o_bytes, (bytes, bytearray)) else ruta_o_bytes
    try:
        with pdfplumber.open(fuente) as pdf:
            texto = "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception as e:  # PDF dañado o que no es PDF
        raise ReciboIlegible(f"No pude abrir el PDF: {e}") from e
    if not texto.strip():
        raise ReciboIlegible("El PDF no tiene texto (¿es un escaneo?).")
    return leer_texto(texto)
