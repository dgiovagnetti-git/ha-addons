"""Lectores de los mails de facturas, expensas y tarjetas.

Funciones puras: reciben remitente, asunto, cuerpo en texto plano y, si el mail trae un PDF, el texto del PDF.
Devuelven una lista de `Lectura` (un mail puede traer más de una cuenta) o una lista vacía si el mail no trae
nada para cargar (promociones, comunicados, "vence hoy" sin monto).

Formatos vistos (2026-11):
- Ecogas (factura_digital@ecogas.com.ar): asunto "ECOGAS - Factura Digital - Vencimiento: DD/MM/AAAA"; cuerpo
  "Total a pagar: $ 1.234,56", "Vence el DD/MM/AAAA", "N° de cuenta: 12345678". El PDF está detrás de un link.
- EPEC (avisos@oficinaepec.com.ar): "Contrato: 0123456789 | alias | Vencimiento DD/MM/AAAA | Saldo al Vto. $ 1.234,56"
  y, al pagar, "Contrato: ... | alias | Comprobante F 123 | Importe $ 1.234,56".
- EPEC "Factura Digital" (asunto "EPEC - Factura Digital", 2026-12): no trae contrato, solo el titular y una tabla
  "Titular : APELLIDO NOMBRE | Descargar | Documento | Vencimiento | Saldo | 714289880 | 23/12/26 | $ 17663,4"
  (año en dos dígitos, sin separador de miles y a veces con un solo decimal).
- Mails reenviados (Outlook, Gmail): el remitente es quien reenvía; el original está en el encabezado citado del cuerpo
  ("De: EPEC - Factura Digital <avisos@oficinaepec.com.ar>", "From: ...").
- ConsorcioAbierto (noreply@consorcioabierto.com): asunto "Expensas <Mes> - <CONSORCIO>"; cuerpo "tu unidad <U>,
  correspondiente a <Mes> <AAAA>", "Cupón de pago N° 000123 - <url>", "1º vencimiento (DD/MM): $1.234,00",
  "2º vencimiento (DD/MM): $1.300,00".
- Cedulón de expensas en PDF adjunto (remitentes que configura cada usuario): "Período: MM / AAAA",
  "Cta. Cte. Nº 1234 / 5", "Primer Vencimiento: DD/MM/AAAA Segundo Vencimiento: DD/MM/AAAA",
  "Importe: $ 1.234,00 Importe: $ 1.300,00".
- Municipalidades con "Boleta Digital" (rioceballos-noresponder@municipalidad.com.ar, 2026-12): asunto
  "CUOTA 12, TASA POR SERVICIO A LA PROPIEDAD"; cuerpo HTML con la tabla "Boletas Corrientes": Tipo de Cuenta | Cuenta |
  Año | Periodo | Descripción | Boleta | 1° Vencimiento | 2° Vencimiento | 3° Vencimiento. **No trae el importe** (está
  en la boleta, detrás de un link): el monto lo completa quien carga la factura (ver correo.procesar_mail).
- Aguas Cordobesas (factura_digital@fd.aguascordobesas.com.ar, 2026-12): asunto "Factura Digital período MM/AAAA";
  cuerpo HTML con "Unidad de Facturación | 123456", "Cliente | TITULAR / CALLE 123 / CP 5009 BARRIO", "Período | 12/2026",
  "Total a Pagar | $ 12345,67" (sin separador de miles), "Vencimiento | 13/01/2027", "Factura 0010-12345678". El PDF está
  detrás de un link. Desde otras direcciones del mismo dominio mandan novedades y avisos: no se leen.
- Tarjetas: ver tarjetas.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import tarjetas as tj

NUM = r"\d[\d.]*,\d{2}"
MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}


@dataclass
class Lectura:
    proveedor: str  # ecogas | epec | aguas | consorcioabierto | cedulon | municipalidad | galicia | bbva | naranja
    tipo: str  # factura | pago
    monto: Decimal | None  # None: el mail no trae el importe (boletas de la municipalidad)
    vencimiento: date | None = None
    periodo: str | None = None  # AAAA-MM
    vencimiento_2: date | None = None
    monto_2: Decimal | None = None
    # Lo que identifica la cuenta en el mail (n.º de cuenta, contrato, alias, unidad, consorcio)
    identificadores: list[str] = field(default_factory=list)
    # Domicilio del servicio: sirve para elegir la cuenta por alias o propiedad si no está cargado el número
    domicilio: str = ""
    notas: str = ""
    usa_pdf: bool = False  # el PDF adjunto es la factura y se guarda con ella


def dec(txt: str) -> Decimal:
    """'1.234,56' → 1234.56; también '17663,4' y '17663'."""
    return Decimal(txt.replace(".", "").replace(",", "."))


def fecha(txt: str) -> date:
    d, m, y = (int(x) for x in re.split(r"[/-]", txt.strip()))
    return date(y + 2000 if y < 100 else y, m, d)


# ---------- por proveedor ----------


def leer_ecogas(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    total = re.search(rf"Total a pagar:?\s*\$?\s*({NUM})", texto, re.I)
    venc = re.search(r"Vence el\s*(\d{2}/\d{2}/\d{4})", texto, re.I) or re.search(
        r"Vencimiento:?\s*(\d{2}/\d{2}/\d{4})", asunto, re.I)
    if not total or not venc:
        return []
    cuenta = re.search(r"N[°º.]?\s*de cuenta:?\s*(\d+)", texto, re.I)
    return [Lectura("ecogas", "factura", dec(total.group(1)), fecha(venc.group(1)),
                    identificadores=[cuenta.group(1)] if cuenta else [])]


_EPEC_SEP = r"\s*\|?\s*"
_EPEC_ALIAS = r"([^|\n]{0,60}?)"


def leer_epec(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    res = []
    aviso = re.compile(
        rf"Contrato:\s*(\d+){_EPEC_SEP}{_EPEC_ALIAS}{_EPEC_SEP}Vencimiento:?\s*(\d{{2}}/\d{{2}}/\d{{4}})"
        rf"{_EPEC_SEP}Saldo al Vto\.?:?\s*\$?\s*({NUM})", re.I)
    for m in aviso.finditer(texto):
        ids = [m.group(1)] + ([m.group(2).strip()] if m.group(2).strip() else [])
        res.append(Lectura("epec", "factura", dec(m.group(4)), fecha(m.group(3)), identificadores=ids))
    pago = re.compile(
        rf"Contrato:\s*(\d+){_EPEC_SEP}{_EPEC_ALIAS}{_EPEC_SEP}Comprobante\s*([\w ]+?){_EPEC_SEP}"
        rf"Importe:?\s*\$?\s*({NUM})", re.I)
    for m in pago.finditer(texto):
        ids = [m.group(1)] + ([m.group(2).strip()] if m.group(2).strip() else [])
        res.append(Lectura("epec", "pago", dec(m.group(4)), identificadores=ids,
                           notas=f"Comprobante {m.group(3).strip()}"))
    if not res:
        res = _leer_epec_factura_digital(texto)
    return res


# Monto de la Factura Digital (EPEC y Aguas Cordobesas): "17663,4", "17.663,40", "17663"
_MONTO = r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?"


def _leer_epec_factura_digital(texto: str) -> list[Lectura]:
    cab = re.search(r"Documento\s*\|?\s*Vencimiento\s*\|?\s*Saldo", texto, re.I)
    if not cab:
        return []
    titular = re.search(r"Titular\s*:\s*([^|\n]+?)\s*(?:\||\n|Descargar)", texto[:cab.start()], re.I)
    ids = [" ".join(titular.group(1).split())] if titular else []
    fila = re.compile(
        rf"(\d{{5,}})\s*\|?\s*(\d{{1,2}}/\d{{1,2}}/\d{{2}}(?:\d{{2}})?)\s*\|?\s*\$\s*({_MONTO})(?![\d.,])")
    res = []
    for m in fila.finditer(texto, cab.end()):
        try:
            venc = fecha(m.group(2))
        except ValueError:
            continue
        res.append(Lectura("epec", "factura", dec(m.group(3)), venc, identificadores=list(ids),
                           notas=f"Documento {m.group(1)}"))
    return res


def leer_aguas(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    # Cada dato va en su celda, con celdas vacías en el medio: se juntan para leer "etiqueta valor"
    plano = re.sub(r"[\s|*]+", " ", texto)
    total = re.search(rf"Total a pagar:?\s*\$?\s*({_MONTO})(?![\d.,])", plano, re.I)
    venc = re.search(r"Vencimiento:?\s*(\d{1,2}/\d{1,2}/\d{4})", plano, re.I)
    if not total or not venc:
        return []
    unidad = re.search(r"Unidad de Facturaci[oó]n:?\s*(\d+)", plano, re.I)
    per = re.search(r"Per[ií]odo:?\s*(\d{1,2})/(\d{4})", f"{plano} {asunto}", re.I)
    factura = re.search(r"Factura\s*(\d{4}-\d{8})", plano, re.I)
    # Debajo de "Cliente": el titular y, en los renglones siguientes, el domicilio
    cliente = re.search(r"\bCliente\b[\s|*]*\n(.*?)Per[ií]odo", texto, re.I | re.S)
    renglones = [r for r in (x.strip(" |*\t\r") for x in cliente.group(1).split("\n")) if r] if cliente else []
    return [Lectura(
        "aguas", "factura", dec(total.group(1)), fecha(venc.group(1)),
        periodo=f"{int(per.group(2)):04d}-{int(per.group(1)):02d}" if per and 1 <= int(per.group(1)) <= 12 else None,
        identificadores=[unidad.group(1)] if unidad else [],
        domicilio=" ".join(renglones[1:]),
        notas=f"Factura {factura.group(1)}" if factura else "",
    )]


def _venc_sin_anio(dia: int, mes: int, periodo: tuple[int, int]) -> date:
    """El mail trae DD/MM: el año es el del período, o el siguiente si el mes ya pasó (dic → ene)."""
    y, pm = periodo
    return date(y + (1 if mes < pm else 0), mes, dia)


# "1º vencimiento (14/12): $1.234,00". En la versión HTML del mail la fecha y el monto van en <b>, y al pasarla a
# texto quedan espacios y saltos de línea: "1º vencimiento ( 14/12 ):\n $1.234,00".
def _vto(n: int) -> str:
    return rf"{n}\s*[º°o]?\s*vencimiento\s*\(\s*(\d{{1,2}})\s*/\s*(\d{{1,2}})\s*\)\s*:?\s*\$?\s*({NUM})"


def leer_consorcioabierto(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    per = re.search(r"correspondiente a\s+([A-Za-zé]+)\s+(\d{4})", texto, re.I)
    v1 = re.search(_vto(1), texto, re.I)
    if not per or not v1 or per.group(1).lower() not in MESES:
        return []
    periodo = (int(per.group(2)), MESES[per.group(1).lower()])
    v2 = re.search(_vto(2), texto, re.I)
    ids = []
    unidad = re.search(r"tu unidad\s+(.+?),\s*correspondiente", texto, re.I | re.S)
    if unidad:
        ids.append(" ".join(unidad.group(1).split()))
    if " - " in asunto:
        ids.append(asunto.rsplit(" - ", 1)[1].strip())
    cupon = re.search(r"Cup[oó]n de pago N[°º]?\s*(\d+)(?:\s*-\s*(https?://\S+))?", texto, re.I)
    return [Lectura(
        "consorcioabierto", "factura", dec(v1.group(3)),
        _venc_sin_anio(int(v1.group(1)), int(v1.group(2)), periodo),
        periodo=f"{periodo[0]:04d}-{periodo[1]:02d}",
        vencimiento_2=_venc_sin_anio(int(v2.group(1)), int(v2.group(2)), periodo) if v2 else None,
        monto_2=dec(v2.group(3)) if v2 else None,
        identificadores=ids,
        notas=(f"Cupón N° {cupon.group(1)}" + (f": {cupon.group(2)}" if cupon.group(2) else "")) if cupon else "",
    )]


def leer_cedulon(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    if not pdf:
        return []
    per = re.search(r"Per[ií]odo:\s*(\d{1,2})\s*/\s*(\d{4})", pdf)
    v1 = re.search(r"Primer Vencimiento:\s*(\d{2}/\d{2}/\d{4})", pdf, re.I)
    imp = re.search(rf"Importe:\s*\$?\s*({NUM})(?:\s+Importe:\s*\$?\s*({NUM}))?", pdf, re.I)
    if not per or not v1 or not imp:
        return []
    v2 = re.search(r"Segundo Vencimiento:\s*(\d{2}/\d{2}/\d{4})", pdf, re.I)
    ids = []
    cta = re.search(r"Cta\.?\s*Cte\.?\s*N[º°o]?\s*(\d+(?:\s*/\s*\d+)?)", pdf, re.I)
    if cta:
        ids.append(re.sub(r"\s+", "", cta.group(1)))
    edificio = re.search(r"Edificio\s+([^\n]+)", pdf)
    if edificio:
        ids.append(edificio.group(1).strip())
    unidad = re.search(r"Unidad:\s*([^\n]+?)(?:\s{2,}|\n|$)", pdf)
    if unidad:
        ids.append(unidad.group(1).strip())
    return [Lectura(
        "cedulon", "factura", dec(imp.group(1)), fecha(v1.group(1)),
        periodo=f"{int(per.group(2)):04d}-{int(per.group(1)):02d}",
        vencimiento_2=fecha(v2.group(1)) if v2 and imp.group(2) else None,
        monto_2=dec(imp.group(2)) if v2 and imp.group(2) else None,
        identificadores=ids, usa_pdf=True,
    )]


_MUNI_FILA = re.compile(
    r"([^|\n]*?)\s*\|\s*(\d+)\s*\|\s*(\d{4})\s*\|\s*(\d{1,3})\s*\|([^|]{0,120})\|\s*(\d+)\s*\|"
    r"\s*(\d{2}/\d{2}/\d{4})\s*\|\s*(\d{2}/\d{2}/\d{4})?\s*\|?")


def _sin_html(texto: str) -> str:
    """Algunos mails traen la tabla en HTML crudo dentro de la parte de texto plano."""
    if "<td" not in texto.lower():
        return texto
    import html
    t = re.sub(r"(?i)</t[dh]\s*>", " | ", texto)
    t = re.sub(r"(?i)</tr\s*>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return html.unescape(t).replace("\xa0", " ")


def leer_municipalidad(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
    """Boleta Digital de la municipalidad: una lectura por fila de la tabla, sin monto."""
    res = []
    for m in _MUNI_FILA.finditer(_sin_html(texto)):
        tipo_cta, cuenta, anio, per, desc, boleta, v1, v2 = (g.strip() if g else g for g in m.groups())
        concepto = " ".join(tipo_cta.split())
        notas = " · ".join(x for x in (concepto, " ".join(desc.split()), f"Boleta {boleta}") if x)
        res.append(Lectura(
            "municipalidad", "factura", None, fecha(v1),
            periodo=f"{int(anio):04d}-{int(per):02d}" if 1 <= int(per) <= 12 else None,
            vencimiento_2=fecha(v2) if v2 else None,
            identificadores=[cuenta], notas=notas,
        ))
    return res


def leer_tarjeta(emisor: str):
    def lector(asunto: str, texto: str, pdf: str | None = None) -> list[Lectura]:
        r = tj.leer(texto, asunto=asunto, emisor=emisor)
        if r is None:
            return []
        notas = []
        if r.total_usd:
            notas.append(f"Saldo en dólares: US$ {r.total_usd}")
        if r.minimo is not None:
            notas.append(f"Pago mínimo: {r.minimo}")
        return [Lectura(emisor, "factura", r.total_ars, r.vencimiento, notas=" · ".join(notas))]
    return lector


LECTORES = {
    "ecogas": leer_ecogas,
    "epec": leer_epec,
    "aguas": leer_aguas,
    "consorcioabierto": leer_consorcioabierto,
    "cedulon": leer_cedulon,
    "municipalidad": leer_municipalidad,
    "galicia": leer_tarjeta("galicia"),
    "bbva": leer_tarjeta("bbva"),
    "naranja": leer_tarjeta("naranja"),
}

# Para buscar en el servidor (IMAP FROM hace búsqueda por subcadena) y para reconocer el remitente.
REMITENTES = {
    "ecogas.com.ar": "ecogas",
    "oficinaepec.com.ar": "epec",
    "fd.aguascordobesas.com.ar": "aguas",  # solo facturas; las novedades salen de @aguascordobesas.com.ar
    "consorcioabierto.com": "consorcioabierto",
    "municipalidad.com.ar": "municipalidad",  # plataforma "Boleta Digital" (Río Ceballos y otras)
    **tj.REMITENTES,
}

# Palabras que tiene que tener el proveedor o el alias de una cuenta para ser candidata a cada lectura.
CLAVES_CUENTA = {
    "ecogas": ["ecogas"],
    "epec": ["epec", "luz"],
    "aguas": ["agua"],
    "consorcioabierto": ["consorcio", "expensa"],
    "cedulon": ["expensa", "cedulon", "cedulón"],
    "municipalidad": ["muni", "tasa"],
    "galicia": ["galicia"],
    "bbva": ["bbva"],
    "naranja": ["naranja"],
}

# Tipo de cuenta que también hace candidata a una cuenta, aunque su nombre no tenga ninguna de las palabras de arriba
# (por ejemplo, una cuenta de tipo expensas que se llama "Lote Río Ceballos").
TIPOS_CUENTA = {
    "consorcioabierto": {"expensas"},
    "cedulon": {"expensas"},
}

# Proveedores cuya cuenta se reconoce por el número exacto aunque su nombre no tenga ninguna de las palabras de arriba
# (la tasa municipal del terreno cargada como "Lote Río Ceballos", con el n.º de cuenta de la muni).
NUMERO_EN_CUALQUIER_CUENTA = {"municipalidad"}


def proveedor_de(remitente: str, cedulones: list[str] | tuple = ()) -> str | None:
    r = remitente.lower()
    if any(c and c.lower() in r for c in cedulones):
        return "cedulon"
    return next((prov for patron, prov in REMITENTES.items() if patron in r), None)


# Encabezado del mensaje original dentro de un reenvío: "De: EPEC <avisos@oficinaepec.com.ar>" (Outlook en español),
# "From: ..." (Outlook en inglés, Gmail "---------- Forwarded message ---------").
_REENVIO = re.compile(r"^\s*\**\s*(?:De|From)\s*:\**\s*(.*?)$", re.I | re.M)
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def reenvio(texto: str) -> tuple[str, str] | None:
    """Si el cuerpo es un reenvío, (remitente original, lo que escribió quien lo reenvió arriba del encabezado)."""
    for m in _REENVIO.finditer(texto[:5000]):
        direccion = _MAIL.search(m.group(1))
        if direccion:
            nota = texto[:m.start()]
            nota = re.sub(r"(?i)Obtener\s+Outlook\s+para\s+\w+|Enviado\s+desde\s+mi\s+\w+|-+\s*(Forwarded message|Mensaje "
                          r"reenviado)\s*-+|<https?://[^>]+>|_{5,}", " ", nota)
            return direccion.group(0).lower(), " ".join(nota.split())
    return None


def leer(remitente: str, asunto: str, texto: str, pdf: str | None = None,
         cedulones: list[str] | tuple = ()) -> tuple[str | None, list[Lectura]]:
    prov = proveedor_de(remitente, cedulones)
    if prov is None:
        # Reenviado a mano (por ejemplo, desde otra casilla): vale el remitente original
        orig = reenvio(texto)
        prov = proveedor_de(orig[0], cedulones) if orig else None
        if prov is None:
            return None, []
        remitente = orig[0]
    lecturas = LECTORES[prov](asunto, texto, pdf)
    if not lecturas and prov == "cedulon":
        # Un remitente conocido (ConsorcioAbierto, por ejemplo) cargado también como remitente de cedulones:
        # si no trae cedulón en PDF, se lee con su lector propio.
        propio = proveedor_de(remitente)
        if propio:
            return propio, LECTORES[propio](asunto, texto, pdf)
    return prov, lecturas
