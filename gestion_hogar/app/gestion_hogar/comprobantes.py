"""Comprobantes de pago (Mercado Pago, homebanking, Pago Fácil…).

Se lee el texto del comprobante (PDF con texto, texto del mail o, si es una imagen, OCR con tesseract) y se busca la
factura pendiente que coincide: mismo monto y, si hay más de una, el número de cuenta, el proveedor o el vencimiento.

Formato visto (Mercado Pago, 2026-11, compartido como imagen PNG): "Comprobante de pago", "DD/mes/AAAA a las HH:MM",
el monto con los centavos en superíndice ("$ 1.234⁵⁶", que el OCR lee mal), el proveedor, "Número de cuenta",
"Vencimiento DD/mmm/AAAA", "Medio de pago" y abajo el ticket de Pago Fácil con el monto "$$$$1234,56".

Otros formatos vistos (2026-12, compartidos desde la app de Mercado Pago / Mercado Libre):
- PDF "Comprobante de pago" con texto: "Viernes, 4 de diciembre de 2026, 13:45 hs.", el monto con los centavos pegados
  ("$ 10.16000" = $ 10.160,00, porque los centavos van en superíndice), "Origen y destino", el beneficiario
  ("RENTAS CORDOBA", "AGUAS CORDOBESAS S A") y el n.º de operación. No trae número de cuenta ni vencimiento.
- Imagen con el monto sin centavos ("$ 19.220"), el n.º de cuenta con otro nombre ("Designacion catastral municipal"),
  y el ticket de Rapipago con el monto en formato inglés ("$19,220.00") y "Periodo a Pagar: 2026/11".
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

log = logging.getLogger(__name__)

MESES = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "set": 9,
         "oct": 10, "nov": 11, "dic": 12}
IMAGENES = {".png", ".jpg", ".jpeg", ".webp"}


MESES_LARGOS = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
                "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}
_FECHA = r"(\d{1,2})\s*/\s*([A-Za-z]{3,10}|\d{1,2})\s*/\s*(\d{4})"


@dataclass
class DatosComprobante:
    texto: str
    montos: set[Decimal] = field(default_factory=set)
    numeros: set[str] = field(default_factory=set)  # tiras de 4 o más dígitos, sin ceros adelante
    fechas: list[date] = field(default_factory=list)
    mercado_pago: bool = False
    monto: Decimal | None = None  # el monto pagado (el grande de arriba), para cargar la factura si no existe
    vencimiento: date | None = None
    periodo: str = ""  # AAAA-MM
    operacion: str = ""  # n.º de operación de Mercado Pago, para no cargar dos veces el mismo pago


def _fecha(d: str, m: str, y: str) -> date | None:
    try:
        mes = int(m) if m.isdigit() else MESES[m.lower()[:3]]
        return date(int(y), mes, int(d))
    except (KeyError, ValueError):
        return None


def _fechas(texto: str) -> list[date]:
    """Fechas en el orden en que aparecen: 04/12/2026, 4/diciembre/2026, 10/dic/2026, 4 de diciembre de 2026."""
    hallazgos = []
    for m in re.finditer(r"\b" + _FECHA + r"\b", texto):
        hallazgos.append((m.start(), _fecha(*m.groups())))
    for m in re.finditer(r"\b(\d{1,2})\s+de\s+([a-záéíóú]+)\s+(?:de\s+|del\s+)?(\d{4})\b", texto, re.I):
        mes = MESES_LARGOS.get(m.group(2).lower())
        if mes:
            try:
                hallazgos.append((m.start(), date(int(m.group(3)), mes, int(m.group(1)))))
            except ValueError:
                pass
    return [f for _, f in sorted(hallazgos, key=lambda x: x[0]) if f]


_MILES = re.compile(r"\d{1,3}(?:\.\d{3})*")


def _lecturas_signo(tira: str) -> list[Decimal]:
    """Lecturas posibles de lo que sigue a un "$" sin coma decimal.

    "19.220" → 19220 · "10.16000" → 10160,00 (centavos en superíndice pegados) · "85050" → 850,50 (Mercado Pago
    siempre separa los miles con punto, así que 4 o más dígitos sin punto son pesos y centavos pegados).
    """
    tira = tira.rstrip(".")
    if not tira or not tira[0].isdigit():
        return []
    res = []
    if "." in tira:
        if _MILES.fullmatch(tira):
            res.append(Decimal(tira.replace(".", "")))
        if len(tira) > 2 and _MILES.fullmatch(tira[:-2]) and "." not in tira[-2:]:
            res.append(Decimal(f"{tira[:-2].replace('.', '')}.{tira[-2:]}"))
    elif len(tira) <= 3:
        res.append(Decimal(tira))
    else:
        res.append(Decimal(f"{tira[:-2]}.{tira[-2:]}"))
    return res


def _montos(texto: str) -> tuple[set[Decimal], Decimal | None]:
    """Todos los montos que aparecen y el primero precedido por "$" (el que Mercado Pago muestra arriba, grande)."""
    montos: set[Decimal] = set()
    for entero, cent in re.findall(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})(?!\d)", texto):
        montos.add(Decimal(f"{entero.replace('.', '')}.{cent}"))  # 1.234,56
    for entero, cent in re.findall(r"\$\s*(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?![\d.,])", texto):
        montos.add(Decimal(f"{entero.replace(',', '')}.{cent}"))  # $19,220.00 (ticket de Rapipago)
    primero = None
    for m in re.finditer(r"\$+\s*([\d.]+)(?![\d,])", texto):
        lecturas = _lecturas_signo(m.group(1))
        montos.update(lecturas)
        if primero is None and lecturas:
            primero = lecturas[0]
    if primero is not None:
        # "$ 12.345" con los centavos mal leídos por el OCR: si en el ticket de abajo está 12.345,67, es ese
        con_centavos = sorted(x for x in montos if int(x) == int(primero) and x != int(x))
        if primero == int(primero) and con_centavos:
            primero = con_centavos[0]
    elif montos:
        primero = max(montos)
    return montos, primero


def leer_texto(texto: str) -> DatosComprobante:
    texto = texto or ""
    montos, monto = _montos(texto)
    numeros = {n.lstrip("0") for n in re.findall(r"\d{4,}", texto) if n.lstrip("0")}
    venc = None
    m = re.search(r"vencimiento\s*:?\s*" + _FECHA, texto, re.I)
    if m:
        venc = _fecha(*m.groups())
    periodo = ""
    m = re.search(r"per[ií]odo(?:\s+a\s+pagar)?\s*:?\s*(\d{4})\s*[/-]\s*(\d{1,2})\b", texto, re.I)
    if m and 1 <= int(m.group(2)) <= 12:
        periodo = f"{m.group(1)}-{int(m.group(2)):02d}"
    else:
        m = re.search(r"per[ií]odo(?:\s+a\s+pagar)?\s*:?\s*(\d{1,2})\s*[/-]\s*(\d{4})\b", texto, re.I)
        if m and 1 <= int(m.group(1)) <= 12:
            periodo = f"{m.group(2)}-{int(m.group(1)):02d}"
    m = re.search(r"operaci[oó]n de mercado pago\s*:?\s*(\d{6,})", texto, re.I)
    return DatosComprobante(texto, montos, numeros, _fechas(texto), "mercado pago" in texto.lower(), monto, venc,
                            periodo, m.group(1) if m else "")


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
    sin_tildes = unicodedata.normalize("NFKD", (s or "").lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sin_tildes)


# Palabras que no sirven para reconocer una cuenta (están en el nombre de muchas)
GENERICAS = {"cordoba", "cordobesa", "cordobesas", "provincia", "ciudad", "servicio", "servicios", "cuenta", "pago",
             "sociedad", "anonima", "impuesto", "impuestos", "tasa", "general", "argentina", "mercado", "casa",
             "depto", "departamento"}


def _palabras(*textos: str) -> list[str]:
    res = []
    for t in textos:
        for p in re.split(r"[\W_]+", t or ""):
            n = _norm(p)
            if len(n) >= 4 and n not in GENERICAS and n not in MESES_LARGOS:
                res.append(n)
    return res


def _numero(c) -> str:
    return re.sub(r"\D", "", c.numero or "").lstrip("0")


def _por_numero(c, datos: DatosComprobante) -> bool:
    num = _numero(c)
    return len(num) >= 4 and (num in datos.numeros or any(len(num) >= 8 and num in n for n in datos.numeros))


def _por_proveedor(c, texto: str) -> bool:
    """Todas las palabras propias del proveedor están en el comprobante ("Aguas Cordobesas" ↔ "AGUAS CORDOBESAS S A",
    "Muni Córdoba" ↔ "Municipalidad de Córdoba")."""
    palabras = _palabras(c.proveedor)
    return bool(palabras) and all(p in texto for p in palabras)


def _por_lugar(c, texto: str) -> bool:
    """El alias o la propiedad de la cuenta aparecen (por ejemplo en el asunto que escribió el usuario)."""
    nombres = [c.alias, c.propiedad.nombre if c.propiedad else ""]
    if any(len(_norm(n)) >= 5 and _norm(n) in texto for n in nombres):  # "9 de Julio" ↔ "agua 9 de julio"
        return True
    return any(p in texto for p in _palabras(*nombres))


def cuenta_del_comprobante(cuentas: list, datos: DatosComprobante, historial: dict | None = None):
    """La cuenta a la que va el comprobante, o None si no se puede saber con seguridad.

    1) el número de cuenta (o designación catastral, n.º de cliente…) aparece en el comprobante;
    2) si no, el beneficiario: una sola cuenta de ese proveedor, o una sola cuyo alias o propiedad también aparece
       (por ejemplo en el asunto del mail), o una sola que ya tuvo una factura de ese mismo monto (las cuotas de Rentas
       se repiten igual todos los meses). historial = {cuenta_id: montos de sus facturas}.
    """
    texto = _norm(datos.texto)
    por_numero = [c for c in cuentas if _por_numero(c, datos)]
    if len(por_numero) == 1:
        return por_numero[0]
    candidatas = por_numero or [c for c in cuentas if _por_proveedor(c, texto)]
    if len(candidatas) == 1:
        return candidatas[0]
    con_lugar = [c for c in candidatas if _por_lugar(c, texto)]
    if len(con_lugar) == 1:
        return con_lugar[0]
    if historial and datos.monto is not None:
        mismo_monto = [c for c in (con_lugar or candidatas) if datos.monto in historial.get(c.id, ())]
        if len(mismo_monto) == 1:
            return mismo_monto[0]
    return None


def del_periodo_de(f, datos: DatosComprobante, fecha_pago: date) -> bool:
    """La factura es la del período que paga el comprobante."""
    if datos.vencimiento:
        return datos.vencimiento in {f.vencimiento, f.vencimiento_2}
    if datos.periodo:
        return f.periodo == datos.periodo
    return abs((f.vencimiento - fecha_pago).days) <= 45  # sin datos del período: la factura de este mes


@dataclass
class Eleccion:
    factura: object | None = None  # factura pendiente a la que se asigna
    cuenta: object | None = None  # cuenta sin factura pendiente que coincida: se crea la factura con el comprobante
    monto: Decimal | None = None
    motivo: str = ""


def _fmt(m: Decimal) -> str:
    return f"{m:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def elegir(pendientes: list, cuentas: list, datos: DatosComprobante, hoy: date | None = None,
           historial: dict | None = None) -> Eleccion:
    """Decide a qué factura pendiente va el comprobante, o a qué cuenta (si la factura no estaba cargada)."""
    texto = _norm(datos.texto)
    fecha_pago = datos.fechas[0] if datos.fechas else (hoy or date.today())

    def monto_de(f) -> Decimal | None:
        for m in (f.monto, f.monto_2):
            if m is not None and Decimal(m) in datos.montos:
                return Decimal(m)
        return None

    def mismo_periodo(f) -> bool:
        return del_periodo_de(f, datos, fecha_pago)

    def puntaje(f) -> int:
        c = f.cuenta
        pts = 2 if _por_numero(c, datos) else 0
        if any(p in texto for p in _palabras(c.proveedor, c.alias)):
            pts += 1
        if f.vencimiento in datos.fechas or (f.vencimiento_2 and f.vencimiento_2 in datos.fechas):
            pts += 1
        return pts

    cuenta = cuenta_del_comprobante(cuentas, datos, historial)
    if cuenta is not None:
        propias = [f for f in pendientes if f.cuenta_id == cuenta.id]
        con_monto = [f for f in propias if monto_de(f) is not None]
        if len(con_monto) == 1:
            return Eleccion(factura=con_monto[0], monto=monto_de(con_monto[0]))
        del_periodo = [f for f in (con_monto or propias) if mismo_periodo(f)]
        if len(del_periodo) == 1:
            f = del_periodo[0]
            return Eleccion(factura=f, monto=monto_de(f) or datos.monto or f.monto_vigente(fecha_pago))
        if del_periodo:
            return Eleccion(motivo=f"Hay más de una factura pendiente de {cuenta.nombre} y no sé a cuál va.")
        if datos.monto is None:
            return Eleccion(motivo=f"Es de {cuenta.nombre}, pero no encontré el monto en el comprobante.")
        return Eleccion(cuenta=cuenta, monto=datos.monto)

    if not datos.montos:
        return Eleccion(motivo="No encontré el monto ni la cuenta en el comprobante.")
    con_monto = [f for f in pendientes if monto_de(f) is not None]
    if not con_monto:
        montos = ", ".join(_fmt(m) for m in ([datos.monto] if datos.monto else sorted(datos.montos)[-3:]))
        return Eleccion(motivo=f"Ninguna factura pendiente tiene ese monto ({montos}) y no reconocí la cuenta.")
    if len(con_monto) > 1:
        puntos = sorted(((puntaje(f), f) for f in con_monto), key=lambda x: -x[0])
        if puntos[0][0] == puntos[1][0]:
            return Eleccion(motivo="Hay más de una factura pendiente con ese monto.")
        con_monto = [puntos[0][1]]
    f = con_monto[0]
    return Eleccion(factura=f, monto=monto_de(f))
