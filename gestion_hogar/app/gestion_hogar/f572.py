"""Lectura del PDF del F.572 Web (SiRADIG): período, cargas de familia y deducciones por rubro.

Del PDF se toman solo los totales por rubro de la sección "3 - Deducciones y desgravaciones". No se guardan
el CUIT, el domicilio ni los proveedores.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from decimal import Decimal

_NUM = r"\d[\d.]*,\d{2}"
RE_RUBRO = re.compile(rf"^(?P<nombre>[^\d$].*?)\s+\$\s*(?P<monto>{_NUM})$")
RE_PERIODO = re.compile(r"Per[ií]odo\s+(\d{4})")
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")

# Palabras del nombre del rubro en SiRADIG → rubro de la app (el primero que coincide)
MAPEO = [
    ("indumentaria", "indumentaria"),
    ("alquiler", "alquiler"),
    ("doméstic", "domestico"),
    ("domestic", "domestico"),
    ("médico-asist", "prepaga"),
    ("medico-asist", "prepaga"),
    ("cuotas médico", "prepaga"),
    ("médicos y paramédicos", "medicos"),
    ("medicos y paramedicos", "medicos"),
    ("honorarios", "medicos"),
    ("donaci", "donaciones"),
    ("seguro", "seguro_vida"),
    ("hipotecari", "hipotecario"),
]


class F572Ilegible(ValueError):
    pass


@dataclass
class RubroF572:
    nombre: str
    monto: Decimal

    @property
    def rubro(self) -> str:
        n = self.nombre.lower()
        return next((clave for palabra, clave in MAPEO if palabra in n), "otro")


@dataclass
class F572:
    anio: int
    rubros: list[RubroF572] = field(default_factory=list)
    cargas_informadas: bool = False
    fecha: str = ""


def _dec(t: str) -> Decimal:
    return Decimal(t.replace(".", "").replace(",", "."))


def leer_texto(texto: str) -> F572:
    if "F.572" not in texto and "SiRADIG" not in texto:
        raise F572Ilegible("No parece un F.572 Web de SiRADIG.")
    m = RE_PERIODO.search(texto)
    if not m:
        raise F572Ilegible("No encontré el período fiscal.")
    f = F572(anio=int(m.group(1)))
    fecha = re.search(r"Lugar y fecha:\s*(\d{2}/\d{2}/\d{4})", texto)
    f.fecha = fecha.group(1) if fecha else ""

    seccion = None
    vistos: set[str] = set()
    for linea in texto.splitlines():
        ln = linea.strip()
        if re.match(r"^1\s*-\s*Detalles de las cargas", ln):
            seccion = "cargas"
            continue
        if re.match(r"^2\s*-\s*", ln):
            seccion = None
            continue
        if re.match(r"^3\s*-\s*Deducciones", ln):
            seccion = "deducciones"
            continue
        if re.match(r"^4\s*-\s*", ln):
            seccion = None
            continue
        if seccion == "cargas" and ln and not ln.lower().startswith("no se informaron"):
            f.cargas_informadas = True
        if seccion != "deducciones" or not ln:
            continue
        if ln.startswith("Deducciones y desgravaciones") or "Subtotal" in ln:
            continue
        r = RE_RUBRO.match(ln)
        if not r:
            continue
        nombre = r.group("nombre").strip()
        if nombre.lower() in MESES or re.match(r"^\d{11}", nombre):
            continue
        if nombre in vistos:  # el encabezado del rubro puede repetirse en la página siguiente
            continue
        vistos.add(nombre)
        f.rubros.append(RubroF572(nombre, _dec(r.group("monto"))))
    return f


def leer_pdf(datos: bytes) -> F572:
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(datos)) as pdf:
            texto = "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception as e:
        raise F572Ilegible(f"No pude abrir el PDF: {e}") from e
    return leer_texto(texto)
