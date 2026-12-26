"""Lectura de facturas por mail (IMAP).

Cada usuario puede configurar su casilla. La app busca, en los últimos N días, los mails de los remitentes
conocidos (lectores_mail.REMITENTES), los lee y carga la factura en la cuenta que corresponde, entre las cuentas
que ese usuario puede ver. Solo lee: no marca como leído, no mueve ni borra nada.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import html
import imaplib
import io
import logging
import re
import uuid
from pathlib import Path
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import comprobantes as cp
from . import lectores_mail as lm
from .config import Settings
from .models import (
    ComprobantePendiente,
    CorreoConfig,
    Cuenta,
    Factura,
    MailLeido,
    Pago,
    Usuario,
    cuentas_visibles,
    facturas_visibles,
)
from .tareas import enviar_notificacion, fmt_monto

log = logging.getLogger(__name__)

MESES_IMAP = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Resultados que no se vuelven a intentar. Los demás (sin_cuenta, error) se reintentan en cada lectura,
# así una cuenta cargada después recibe las facturas que ya habían llegado.
FINALES = {"factura", "pago", "repetido", "sin_factura", "ignorado", "comprobante"}
SIN_DATOS = "El mail no trae monto ni vencimiento."
# Los mails que quedaron "sin datos" antes de esta fecha se vuelven a leer: un lector corregido después
# (0.10.1: expensas de ConsorcioAbierto en HTML; 0.10.4: remitente cargado también como cedulón, Galicia nuevo) tiene que poder cargar lo que antes descartó.
RELEER_SIN_DATOS_ANTES = datetime(2026, 12, 4)


# ---------- mensaje → texto ----------


@dataclass
class Mail:
    message_id: str
    remitente: str
    destinatarios: list[str]
    asunto: str
    fecha: datetime | None
    texto: str
    pdf: bytes | None = None
    pdf_texto: str | None = None
    adjuntos: list[tuple[str, bytes]] = field(default_factory=list)  # (extensión, datos) de PDF e imágenes


def html_a_texto(h: str) -> str:
    h = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", h)
    h = re.sub(r"(?i)</t[dh]\s*>", " | ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table)\s*>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h).replace("\xa0", " ")
    h = re.sub(r"[ \t]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n", h).strip()


def texto_pdf(datos: bytes) -> str | None:
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover
        return None
    try:
        with pdfplumber.open(io.BytesIO(datos)) as pdf:
            return "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception:  # PDF dañado o escaneado
        log.warning("No se pudo leer el PDF adjunto", exc_info=True)
        return None


def extraer(msg: EmailMessage, con_pdf: bool = True) -> Mail:
    partes_txt, partes_html, pdf, adjuntos = [], [], None, []
    for parte in msg.walk():
        if parte.is_multipart():
            continue
        tipo = parte.get_content_type()
        nombre = (parte.get_filename() or "").lower()
        if tipo == "application/pdf" or nombre.endswith(".pdf"):
            if con_pdf:
                datos = parte.get_payload(decode=True)
                pdf = pdf or datos
                adjuntos.append((".pdf", datos))
        elif tipo.startswith("image/") and (parte.get_content_disposition() == "attachment" or nombre):
            ext = Path(nombre).suffix if Path(nombre).suffix in cp.IMAGENES else "." + tipo.split("/")[1]
            if ext in cp.IMAGENES:
                adjuntos.append((ext, parte.get_payload(decode=True)))
        elif parte.get_content_disposition() == "attachment":
            continue
        elif tipo == "text/plain":
            partes_txt.append(parte.get_content())
        elif tipo == "text/html":
            partes_html.append(html_a_texto(parte.get_content()))
    texto = "\n".join(partes_html) if partes_html else "\n".join(partes_txt)
    try:
        fecha = parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
    except (TypeError, ValueError):
        fecha = None
    remitente = (getaddresses([str(msg.get("From", ""))]) or [("", "")])[0][1].lower()
    dest = [a.lower() for _, a in getaddresses([str(msg[h]) for h in ("To", "Cc", "X-Original-To") if msg[h]]) if a]
    asunto = str(msg.get("Subject", "")).strip()
    mid = str(msg.get("Message-ID", "")).strip()
    if not mid:
        mid = "sin-id:" + hashlib.sha1(f"{remitente}|{asunto}|{msg.get('Date', '')}".encode()).hexdigest()
    return Mail(mid, remitente, dest, asunto, fecha, texto, pdf, texto_pdf(pdf) if pdf else None, adjuntos)


# ---------- lectura → cuenta ----------


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _digitos(s: str) -> str:
    return re.sub(r"\D", "", s or "").lstrip("0")


def elegir_cuenta(cuentas: list[Cuenta], lectura: lm.Lectura, pista: str = "") -> tuple[Cuenta | None, str]:
    """La cuenta de la lectura entre las del usuario, o None con el motivo.

    `pista`: lo que escribió el usuario (asunto o texto de un reenvío) y el domicilio del servicio, si el mail lo trae. Si el mail no trae un número que la identifique,
    sirve para elegir entre varias cuentas del mismo proveedor por su alias o su propiedad ("EPEC casa mami")."""
    claves = lm.CLAVES_CUENTA[lectura.proveedor]
    tipos = lm.TIPOS_CUENTA.get(lectura.proveedor, set())
    candidatas = [c for c in cuentas if c.activa and (c.tipo in tipos
                  or any(k in _norm(f"{c.proveedor} {c.alias}") for k in claves))]
    ids = {_norm(i) for i in lectura.identificadores if _norm(i)}
    nums = {_digitos(i) for i in lectura.identificadores if _digitos(i)}

    def coincide(c: Cuenta) -> bool:
        return bool((c.numero and (_norm(c.numero) in ids or (_digitos(c.numero) and _digitos(c.numero) in nums)))
                    or (c.alias and _norm(c.alias) in ids))

    exactas = [c for c in candidatas if coincide(c)]
    if not exactas and (tipos or lectura.proveedor in lm.NUMERO_EN_CUALQUIER_CUENTA):
        # Una cuenta con el número o alias exacto que trae el mail (texto, no solo dígitos), aunque se llame distinto
        exactas = [c for c in cuentas if c.activa and c not in candidatas
                   and ((c.numero and _norm(c.numero) in ids) or (c.alias and _norm(c.alias) in ids))]
    if len(exactas) == 1:
        return exactas[0], ""
    if len(exactas) > 1:
        return None, "Hay más de una cuenta con ese número o alias."
    libres = [c for c in candidatas if not c.numero]
    if len(candidatas) == 1 and libres:
        return libres[0], ""
    texto_pista = cp._norm(pista)
    por_pista = [c for c in candidatas if texto_pista and cp._por_lugar(c, texto_pista)]
    if len(por_pista) == 1:
        return por_pista[0], ""
    ref = ", ".join(lectura.identificadores) or "sin número en el mail"
    if not candidatas:
        return None, f"No hay una cuenta de {lectura.proveedor} ({ref})."
    return None, (f"No sé a cuál cuenta de {lectura.proveedor} va. Cargá en la cuenta el número o alias: {ref}, "
                  "o reenviá el mail con el alias o la propiedad en el asunto.")


# ---------- carga ----------


def _guardar_pdf(settings: Settings, datos: bytes) -> str:
    nombre = f"{uuid.uuid4().hex}.pdf"
    (settings.archivos_dir / nombre).write_bytes(datos)
    return nombre


def procesar_mail(db: Session, settings: Settings, cfg: CorreoConfig, mail: Mail) -> list[MailLeido]:
    """Carga lo que traiga el mail. Devuelve un registro por lectura (o uno solo si no hay nada para cargar)."""
    base = dict(usuario_id=cfg.usuario_id, message_id=mail.message_id, remitente=mail.remitente[:200],
                asunto=mail.asunto[:300], fecha=mail.fecha.astimezone(UTC).replace(tzinfo=None) if mail.fecha else None)
    prov, lecturas = lm.leer(mail.remitente, mail.asunto, mail.texto, mail.pdf_texto, cfg.cedulones)
    if not lecturas and cfg.es_comprobante(mail.remitente, mail.destinatarios):
        # A la dirección de comprobantes: es un comprobante, salvo que sea una factura reenviada que se pudo leer
        return [_comprobante_de_mail(db, settings, cfg, mail, base)]
    if prov is None:
        return [MailLeido(**base, resultado="ignorado", detalle="No es de un remitente conocido (ni un reenvío de uno).")]
    reenvio = lm.reenvio(mail.texto) if lm.proveedor_de(mail.remitente, cfg.cedulones) is None else None
    # El remitente también: "rioceballos-noresponder@municipalidad.com.ar" dice de qué municipalidad es
    origen = reenvio[0] if reenvio else mail.remitente
    pista = f"{mail.asunto} {reenvio[1] if reenvio else ''} {origen.split('@')[0]}"
    if prov == "naranja":
        destino = cfg.destinatario_naranja.strip().lower()
        if not destino or destino not in mail.destinatarios:
            return [MailLeido(**base, resultado="ignorado",
                              detalle="Resumen de Naranja X para otra dirección (ver destinatario de Naranja).")]
    if not lecturas:
        # Para poder ver en el log del add-on qué texto recibió el lector cuando no encontró nada
        i = mail.texto.lower().find("vencimiento")
        muestra = " ".join(mail.texto[max(0, i - 200):i + 200].split()) if i >= 0 else " ".join(mail.texto[:300].split())
        log.warning("Mail sin datos: remitente=%s lector=%s asunto=%r texto=%r", mail.remitente, prov, mail.asunto, muestra)
        return [MailLeido(**base, resultado="ignorado", detalle=SIN_DATOS)]

    cuentas = list(db.scalars(cuentas_visibles(cfg.usuario_id)))
    registros = []
    for lec in lecturas:
        cuenta, motivo = elegir_cuenta(cuentas, lec, f"{pista} {lec.domicilio}")
        if cuenta is None:
            registros.append(MailLeido(**base, resultado="sin_cuenta", detalle=motivo))
            continue
        if lec.tipo == "pago":
            registros.append(_registrar_pago(db, cfg, cuenta, lec, mail, base))
            continue
        if lec.proveedor in {"galicia", "bbva", "naranja"}:
            clave = f"tarjeta:{cuenta.id}:{lec.vencimiento.isoformat()}"
        else:
            clave = f"mail:{lec.proveedor}:{cuenta.id}:{lec.vencimiento.isoformat()}"
        existente = db.scalar(select(Factura).where(Factura.id_origen == clave)) or db.scalar(
            select(Factura).where(Factura.cuenta_id == cuenta.id, Factura.vencimiento == lec.vencimiento))
        if existente:
            registros.append(MailLeido(**base, resultado="repetido", factura_id=existente.id,
                                       detalle=f"Ya estaba cargada en {cuenta.nombre}."))
            continue
        monto, notas = lec.monto, lec.notas
        if monto is None:
            monto, aviso = monto_estimado(db, cuenta)
            notas = " · ".join(x for x in (notas, aviso) if x)
        f = Factura(
            cuenta_id=cuenta.id,
            periodo=lec.periodo or f"{lec.vencimiento.year:04d}-{lec.vencimiento.month:02d}",
            vencimiento=lec.vencimiento, monto=monto,
            vencimiento_2=lec.vencimiento_2, monto_2=lec.monto_2,
            origen="mail", id_origen=clave, notas=notas,
            archivo=_guardar_pdf(settings, mail.pdf) if lec.usa_pdf and mail.pdf else "",
        )
        db.add(f)
        db.flush()
        registros.append(MailLeido(
            **base, resultado="factura", factura_id=f.id,
            detalle=f"{cuenta.nombre}: {fmt_monto(monto)}{' (estimado)' if lec.monto is None else ''}, "
                   f"vence {lec.vencimiento:%d/%m/%Y}."))
    return registros


# Nota de las facturas cargadas sin importe (el mail de la municipalidad no lo trae). Mientras esté en las notas,
# el primer pago o comprobante que se asigne a la factura fija el monto.
MONTO_ESTIMADO = "Monto estimado: el mail no trae el importe"


def monto_estimado(db: Session, cuenta: Cuenta) -> tuple[Decimal, str]:
    """El monto de la cuota anterior de la cuenta (las tasas se repiten), o 0 si no hay ninguna."""
    anterior = db.scalar(select(Factura).where(Factura.cuenta_id == cuenta.id, Factura.monto > 0)
                         .order_by(Factura.vencimiento.desc()))
    if anterior is None:
        return Decimal(0), f"{MONTO_ESTIMADO}; completalo con la boleta."
    return Decimal(anterior.monto), (f"{MONTO_ESTIMADO} (es el de la cuota {anterior.periodo}); "
                                     "revisalo con la boleta.")


def ajustar_monto_estimado(f: Factura, monto: Decimal) -> None:
    """Al pagar una factura de monto estimado, el monto pagado pasa a ser el de la factura."""
    if MONTO_ESTIMADO in (f.notas or ""):
        f.monto = monto
        f.notas = " · ".join(p for p in f.notas.split(" · ") if MONTO_ESTIMADO not in p)


def _registrar_pago(db: Session, cfg: CorreoConfig, cuenta: Cuenta, lec: lm.Lectura, mail: Mail, base: dict):
    """Aviso de pago (EPEC): se anota en la factura pendiente de esa cuenta con el mismo monto."""
    pendientes = db.scalars(
        select(Factura).where(Factura.cuenta_id == cuenta.id).order_by(Factura.vencimiento.desc()))
    for f in pendientes:
        if f.pagada:
            continue
        if lec.monto in {Decimal(f.monto), Decimal(f.monto_2 or -1)}:
            fecha = (mail.fecha.date() if mail.fecha else date.today())
            f.pagos.append(Pago(fecha=fecha, monto=lec.monto, medio=f"{lec.proveedor.upper()} (aviso de pago)",
                                usuario_id=cfg.usuario_id))
            return MailLeido(**base, resultado="pago", factura_id=f.id,
                             detalle=f"Pago de {fmt_monto(lec.monto)} anotado en {cuenta.nombre} ({f.periodo}).")
    return MailLeido(**base, resultado="sin_factura",
                     detalle=f"Pago de {fmt_monto(lec.monto)} en {cuenta.nombre} sin factura pendiente de ese monto.")


# ---------- comprobantes de pago ----------


def facturas_pendientes(db: Session, usuario_id: str, hoy: date) -> list[Factura]:
    lista = db.scalars(facturas_visibles(usuario_id).where(
        Factura.vencimiento >= hoy - timedelta(days=150), Factura.vencimiento <= hoy + timedelta(days=90))
        .order_by(Factura.vencimiento))
    return [f for f in lista if not f.pagada]


def _guardar(settings: Settings, ext: str, datos: bytes) -> str:
    nombre = f"{uuid.uuid4().hex}{ext}"
    (settings.archivos_dir / nombre).write_bytes(datos)
    return nombre


def _medio(datos_cp: cp.DatosComprobante) -> str:
    medio = "Mercado Pago" if datos_cp.mercado_pago else "Comprobante"
    return f"{medio} · op. {datos_cp.operacion}" if datos_cp.operacion else medio


def _factura_desde_comprobante(db: Session, cuenta: Cuenta, datos_cp: cp.DatosComprobante, monto: Decimal,
                               fecha_pago: date) -> Factura:
    """La factura no estaba cargada: se crea con los datos del comprobante (queda pagada con él)."""
    venc = datos_cp.vencimiento or fecha_pago
    f = Factura(cuenta_id=cuenta.id, periodo=datos_cp.periodo or f"{venc.year:04d}-{venc.month:02d}",
                vencimiento=venc, monto=monto, origen="comprobante",
                id_origen=f"comprobante:{datos_cp.operacion}" if datos_cp.operacion else None,
                notas="Cargada desde el comprobante de pago.")
    db.add(f)
    db.flush()
    return f


def asignar_comprobante(db: Session, usuario_id: str, datos_cp: cp.DatosComprobante, nombre: str,
                        fecha_pago: date, hoy: date) -> tuple[Factura | None, str]:
    """Busca la factura (o la cuenta) del comprobante y anota el pago. (factura, detalle) o (None, motivo)."""
    if datos_cp.operacion:  # el mismo comprobante mandado dos veces
        pago = db.scalar(select(Pago).join(Factura).where(Pago.medio.endswith(f"op. {datos_cp.operacion}")))
        repetida = pago.factura if pago else db.scalar(
            select(Factura).where(Factura.id_origen == f"comprobante:{datos_cp.operacion}"))
        if repetida is not None:
            return repetida, f"Ese comprobante ya estaba cargado en {repetida.cuenta.nombre} ({repetida.periodo})."
    cuentas = [c for c in db.scalars(cuentas_visibles(usuario_id)) if c.activa]
    historial: dict[int, set[Decimal]] = {}
    for f in db.scalars(facturas_visibles(usuario_id).where(Factura.vencimiento >= hoy - timedelta(days=400))):
        historial.setdefault(f.cuenta_id, set()).update(
            Decimal(m) for m in (f.monto, f.monto_2) if m is not None)
    el = cp.elegir(facturas_pendientes(db, usuario_id, hoy), cuentas, datos_cp, hoy, historial)
    if el.factura is None and el.cuenta is None:
        return None, el.motivo
    if el.factura is not None:
        factura, nueva = el.factura, False
    else:
        # ¿Ya la había marcado pagada a mano? Se le adjunta el comprobante en vez de crear otra factura
        pagadas = [f for f in db.scalars(select(Factura).where(Factura.cuenta_id == el.cuenta.id))
                   if f.pagada and cp.del_periodo_de(f, datos_cp, fecha_pago)
                   and (datos_cp.vencimiento or datos_cp.periodo or Decimal(f.monto) in datos_cp.montos)]
        if len(pagadas) == 1:
            f = pagadas[0]
            sin_comprobante = next((p for p in f.pagos if not p.comprobante), None)
            if sin_comprobante is not None and nombre:
                sin_comprobante.comprobante = nombre
                db.flush()
                return f, f"{f.cuenta.nombre} ({f.periodo}) ya estaba pagada; quedó adjunto el comprobante."
            return f, f"{f.cuenta.nombre} ({f.periodo}) ya estaba pagada."
        factura, nueva = _factura_desde_comprobante(db, el.cuenta, datos_cp, el.monto, fecha_pago), True
    ajustar_monto_estimado(factura, el.monto)
    factura.pagos.append(Pago(fecha=fecha_pago, monto=el.monto, comprobante=nombre, usuario_id=usuario_id,
                              medio=_medio(datos_cp)))
    db.flush()
    detalle = f"Comprobante de {fmt_monto(el.monto)} asignado a {factura.cuenta.nombre} ({factura.periodo})"
    return factura, detalle + (", factura creada con el comprobante." if nueva else ".")


def registrar_comprobante(db: Session, settings: Settings, usuario_id: str, archivo: tuple[str, bytes] | None,
                          texto_extra: str, asunto: str, fecha: date | None, hoy: date) -> tuple[str, str, int | None]:
    """Lee el comprobante y lo asigna a la factura que coincide, o lo deja pendiente.

    Devuelve (resultado, detalle, factura_id) con resultado "pago" o "comprobante" (quedó para asignar a mano).
    """
    textos = [asunto, texto_extra]
    if archivo:
        ext, datos = archivo
        textos.append((texto_pdf(datos) if ext == ".pdf" else cp.ocr(datos, ext)) or "")
    datos_cp = cp.leer_texto("\n".join(t for t in textos if t))
    fecha_pago = fecha or (datos_cp.fechas[0] if datos_cp.fechas else hoy)
    if not archivo and not datos_cp.montos:
        return "ignorado", "El mail no trae comprobante (ni adjunto ni monto).", None
    nombre = _guardar(settings, archivo[0], archivo[1]) if archivo else ""
    factura, detalle = asignar_comprobante(db, usuario_id, datos_cp, nombre, fecha_pago, hoy)
    if factura is not None:
        return "pago", detalle, factura.id
    motivo = detalle
    if archivo and not hay_texto(datos_cp) and not cp.hay_ocr():
        motivo = "No se pudo leer la imagen (falta el OCR)."
    db.add(ComprobantePendiente(usuario_id=usuario_id, archivo=nombre, asunto=asunto[:300], fecha=fecha_pago,
                                texto=datos_cp.texto[:5000], motivo=motivo))
    db.flush()
    return "comprobante", f"Comprobante para asignar a mano: {motivo}", None


def reintentar_comprobantes(db: Session, usuario_id: str, hoy: date) -> int:
    """Vuelve a intentar asignar los comprobantes que quedaron para asignar (por ejemplo, después de cargar la factura
    o la cuenta, o de una versión que lee mejor). Devuelve cuántos se asignaron."""
    asignados = 0
    for c in list(db.scalars(select(ComprobantePendiente).where(ComprobantePendiente.usuario_id == usuario_id))):
        datos_cp = cp.leer_texto(c.texto)
        factura, motivo = asignar_comprobante(db, usuario_id, datos_cp, c.archivo, c.fecha or hoy, hoy)
        if factura is None:
            c.motivo = motivo
            continue
        db.delete(c)
        asignados += 1
    db.flush()
    return asignados


def _monto_form(texto: str) -> Decimal | None:
    """Monto escrito a mano: "12.345,67", "12345.67" o "12345"."""
    t = (texto or "").strip().replace("$", "").replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        m = Decimal(t)
    except ArithmeticError:
        return None
    return m if m > 0 else None


def hay_texto(d: cp.DatosComprobante) -> bool:
    return bool(d.montos or d.numeros)


def _comprobante_de_mail(db: Session, settings: Settings, cfg: CorreoConfig, mail: Mail, base: dict) -> MailLeido:
    adjunto = next(((e, d) for e, d in mail.adjuntos if e != ".pdf"), None) or (mail.adjuntos[0] if mail.adjuntos else None)
    hoy = date.today()
    resultado, detalle, fid = registrar_comprobante(
        db, settings, cfg.usuario_id, adjunto, mail.texto, mail.asunto, None, hoy)
    return MailLeido(**base, resultado=resultado, detalle=detalle, factura_id=fid)


# ---------- IMAP ----------


def _fecha_imap(d: date) -> str:
    return f"{d.day:02d}-{MESES_IMAP[d.month - 1]}-{d.year}"


def buscar_mails(cfg: CorreoConfig, desde: date, ya_leidos: set[str]) -> Iterator[Mail]:
    """Mails de los remitentes conocidos desde una fecha, salteando los ya procesados (por Message-ID)."""
    with imaplib.IMAP4_SSL(cfg.servidor, cfg.puerto, timeout=30) as imap:
        imap.login(cfg.usuario, cfg.password)
        typ, _ = imap.select(f'"{cfg.carpeta}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"No existe la carpeta {cfg.carpeta}")
        uids: set[bytes] = set()
        for patron in [*lm.REMITENTES, *cfg.cedulones]:
            typ, data = imap.uid("SEARCH", None, "SINCE", _fecha_imap(desde), "FROM", f'"{patron}"')
            if typ == "OK" and data and data[0]:
                uids.update(data[0].split())
            # Reenviados a mano (desde otra casilla): el remitente original queda en el cuerpo
            typ, data = imap.uid("SEARCH", None, "SINCE", _fecha_imap(desde), "OR", "SUBJECT", '"FW"',
                                 "OR", "SUBJECT", '"RV:"', "SUBJECT", '"Reenv"', "BODY", f'"{patron}"')
            if typ == "OK" and data and data[0]:
                uids.update(data[0].split())
        if cfg.direccion_comprobantes:
            typ, data = imap.uid("SEARCH", None, "SINCE", _fecha_imap(desde), "TO", f'"{cfg.direccion_comprobantes}"')
            if typ == "OK" and data and data[0]:
                uids.update(data[0].split())
        if cfg.direccion_propia:
            # Comprobantes que te mandaste a otra dirección con + (por ejemplo +home): se filtran en procesar_mail
            typ, data = imap.uid("SEARCH", None, "SINCE", _fecha_imap(desde), "FROM", f'"{cfg.direccion_propia}"',
                                 "TO", '"+"')
            if typ == "OK" and data and data[0]:
                uids.update(data[0].split())
        for uid in sorted(uids, key=int):
            typ, data = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            cab = next((p[1] for p in data if isinstance(p, tuple)), b"")
            mid = str(email.message_from_bytes(cab, policy=email.policy.default).get("Message-ID", "")).strip()
            if mid and mid in ya_leidos:
                continue
            typ, data = imap.uid("FETCH", uid, "(BODY.PEEK[])")
            crudo = next((p[1] for p in data if isinstance(p, tuple)), None)
            if crudo:
                yield extraer(email.message_from_bytes(crudo, policy=email.policy.default))


def leer_casilla(db: Session, settings: Settings, cfg: CorreoConfig, hoy: date, buscar=buscar_mails) -> dict:
    ya = set(db.scalars(select(MailLeido.message_id).where(
        MailLeido.usuario_id == cfg.usuario_id, MailLeido.resultado.in_(FINALES),
        ~((MailLeido.resultado == "ignorado") & (MailLeido.detalle == SIN_DATOS)
          & (MailLeido.leido < RELEER_SIN_DATOS_ANTES)))))
    res = {"leidos": 0, "facturas": 0, "pagos": 0, "comprobantes": 0, "sin_cuenta": 0}
    nuevas: list[str] = []
    try:  # los que quedaron para asignar: quizás ahora está la factura o la cuenta
        res["pagos"] += reintentar_comprobantes(db, cfg.usuario_id, hoy)
        db.commit()
    except Exception:
        log.exception("Error reintentando los comprobantes para asignar")
        db.rollback()
    try:
        for mail in buscar(cfg, hoy - timedelta(days=cfg.dias), ya):
            if mail.message_id in ya:
                continue
            res["leidos"] += 1
            try:
                registros = procesar_mail(db, settings, cfg, mail)
            except Exception as e:  # un mail raro no frena al resto
                log.exception("Error leyendo el mail %s", mail.asunto)
                db.rollback()
                registros = [MailLeido(usuario_id=cfg.usuario_id, message_id=mail.message_id,
                                       remitente=mail.remitente[:200], asunto=mail.asunto[:300],
                                       resultado="error", detalle=str(e)[:500])]
            # Un registro por mail: si hubo varias lecturas, se guarda la más relevante y se juntan los detalles
            orden = ["factura", "pago", "comprobante", "sin_cuenta", "sin_factura", "repetido", "error", "ignorado"]
            principal = min(registros, key=lambda r: orden.index(r.resultado))
            principal.detalle = " ".join(r.detalle for r in registros)
            if any(r.resultado == "sin_cuenta" for r in registros) and principal.resultado != "sin_cuenta":
                principal.resultado = "sin_cuenta"  # que se reintente lo que faltó; las facturas no se duplican
            for r in registros:
                if r.resultado == "factura":
                    res["facturas"] += 1
                    nuevas.append(r.detalle)
                elif r.resultado == "pago":
                    res["pagos"] += 1
                elif r.resultado == "sin_cuenta":
                    res["sin_cuenta"] += 1
                elif r.resultado == "comprobante":
                    res["comprobantes"] += 1
            previo = db.scalar(select(MailLeido).where(
                MailLeido.usuario_id == cfg.usuario_id, MailLeido.message_id == mail.message_id))
            if previo:
                db.delete(previo)
                db.flush()
            db.add(principal)
            db.commit()
        cfg.ultimo_error = ""
    except (imaplib.IMAP4.error, OSError, RuntimeError) as e:
        db.rollback()
        cfg.ultimo_error = f"{type(e).__name__}: {e}"[:500]
        res["error"] = cfg.ultimo_error
    cfg.ultima_lectura = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    if nuevas:
        _avisar(db, settings, cfg, nuevas)
    return res


def _avisar(db: Session, settings: Settings, cfg: CorreoConfig, nuevas: list[str]) -> None:
    u = db.get(Usuario, cfg.usuario_id)
    servicio = (u.notify_service if u else "") or settings.notify_service
    if not servicio:
        return
    try:
        enviar_notificacion(settings, servicio, f"Llegaron {len(nuevas)} facturas por mail", "\n".join(nuevas))
    except Exception:
        log.warning("No se pudo mandar el aviso de facturas nuevas", exc_info=True)


def leer_todas(db: Session, settings: Settings, hoy: date) -> dict:
    res = {}
    for cfg in db.scalars(select(CorreoConfig).where(CorreoConfig.activo.is_(True))):
        if cfg.usuario and cfg.password:
            res[cfg.usuario_id] = leer_casilla(db, settings, cfg, hoy)
    return res


# ---------- web ----------


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy) -> APIRouter:
    router = APIRouter(prefix="/correo")

    def pagina(request: Request, db: Session, user: Usuario, resultado=None, error=None, aviso=None):
        cfg = db.get(CorreoConfig, user.id)
        mails = list(db.scalars(select(MailLeido).where(MailLeido.usuario_id == user.id)
                                .order_by(MailLeido.fecha.desc().nulls_last(), MailLeido.id.desc()).limit(60)))
        pendientes = list(db.scalars(select(ComprobantePendiente).where(ComprobantePendiente.usuario_id == user.id)
                                     .order_by(ComprobantePendiente.id.desc())))
        return render(request, "correo.html", user, cfg=cfg, mails=mails, resultado=resultado, error=error,
                      remitentes=sorted(lm.REMITENTES), comprobantes=pendientes,
                      facturas_pend=facturas_pendientes(db, user.id, hoy()) if pendientes else [],
                      cuentas=sorted((c for c in db.scalars(cuentas_visibles(user.id)) if c.activa),
                                     key=lambda c: c.nombre.lower()) if pendientes else [],
                      hay_ocr=cp.hay_ocr(), aviso=aviso)

    @router.get("", response_class=HTMLResponse)
    def correo(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return pagina(request, db, user)

    @router.post("")
    def correo_guardar(request: Request, servidor: str = Form("imap.gmail.com"), puerto: int = Form(993),
                       usuario: str = Form(""), password: str = Form(""), carpeta: str = Form("INBOX"),
                       dias: int = Form(45), destinatario_naranja: str = Form(""), remitentes_cedulon: str = Form(""),
                       activo: str = Form(""),
                       user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        if not 1 <= dias <= 365:
            raise HTTPException(400, "Los días tienen que estar entre 1 y 365.")
        cfg = db.get(CorreoConfig, user.id) or CorreoConfig(usuario_id=user.id)
        cfg.servidor, cfg.puerto = servidor.strip() or "imap.gmail.com", puerto
        cfg.usuario, cfg.carpeta, cfg.dias = usuario.strip(), carpeta.strip() or "INBOX", dias
        cfg.destinatario_naranja = destinatario_naranja.strip().lower()
        cfg.remitentes_cedulon = ", ".join(x.strip().lower() for x in remitentes_cedulon.split(",") if x.strip())
        cfg.activo = bool(activo)
        if password.strip():  # vacío = conservar la que estaba
            cfg.password = password.replace(" ", "")
        db.add(cfg)
        db.commit()
        return redirigir(request, "/correo")

    @router.post("/borrar")
    def correo_borrar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cfg = db.get(CorreoConfig, user.id)
        if cfg:
            db.delete(cfg)
            db.commit()
        return redirigir(request, "/correo")

    @router.post("/releer/{mid}", response_class=HTMLResponse)
    def correo_releer(request: Request, mid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        """Olvida que un mail ya se leyó y lee la casilla: sirve después de corregir una cuenta o un lector."""
        m = db.get(MailLeido, mid)
        if m and m.usuario_id == user.id:
            db.delete(m)
            db.commit()
        # Si no está (la página era vieja y una lectura ya lo reemplazó), igual se lee la casilla
        return correo_leer(request, user, db)

    @router.post("/leer", response_class=HTMLResponse)
    def correo_leer(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cfg = db.get(CorreoConfig, user.id)
        if cfg is None or not cfg.usuario or not cfg.password:
            return pagina(request, db, user, error="Primero cargá la casilla y la contraseña de aplicación.")
        return pagina(request, db, user, resultado=leer_casilla(db, settings, cfg, hoy()))

    # ---------- comprobantes ----------

    def comprobante_o_404(db: Session, user: Usuario, cid: int) -> ComprobantePendiente:
        c = db.get(ComprobantePendiente, cid)
        if c is None or c.usuario_id != user.id:
            raise HTTPException(404, "No existe o no lo podés ver.")
        return c

    @router.post("/comprobante", response_class=HTMLResponse)
    def comprobante_subir(request: Request, archivo: UploadFile = File(...), user: Usuario = Depends(get_user),
                          db: Session = Depends(get_db)):
        ext = Path(archivo.filename or "").suffix.lower()
        if ext not in cp.IMAGENES | {".pdf"}:
            raise HTTPException(400, f"Tipo de archivo no permitido ({ext}). Usá PDF o imagen.")
        datos = archivo.file.read(15 * 1024 * 1024 + 1)
        if len(datos) > 15 * 1024 * 1024:
            raise HTTPException(400, "El archivo supera los 15 MB.")
        resultado, detalle, _ = registrar_comprobante(db, settings, user.id, (ext, datos), "",
                                                      archivo.filename or "", None, hoy())
        db.commit()
        return pagina(request, db, user, aviso=detalle)

    @router.get("/comprobante/{cid}/archivo")
    def comprobante_archivo(cid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        c = comprobante_o_404(db, user, cid)
        if not c.archivo:
            raise HTTPException(404)
        return FileResponse(settings.archivos_dir / c.archivo, filename=f"comprobante{Path(c.archivo).suffix}")

    @router.post("/comprobante/{cid}/asignar")
    def comprobante_asignar(request: Request, cid: int, destino: str = Form(""), factura_id: int | None = Form(None),
                            monto: str = Form(""), user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        """destino "f:<id>" = factura pendiente; "c:<id>" = cuenta (se crea la factura con el comprobante)."""
        c = comprobante_o_404(db, user, cid)
        h = hoy()
        datos = cp.leer_texto(c.texto)
        tipo, _, ident = (destino or (f"f:{factura_id}" if factura_id else "")).partition(":")
        if not ident.isdigit():
            raise HTTPException(400, "Elegí una factura o una cuenta.")
        if tipo == "c":
            cuenta = db.scalar(cuentas_visibles(user.id).where(Cuenta.id == int(ident)))
            if cuenta is None:
                raise HTTPException(404, "No existe esa cuenta o no la podés ver.")
            importe = _monto_form(monto) or datos.monto
            if importe is None:
                return pagina(request, db, user, error="No pude leer el monto del comprobante: escribilo.")
            f = _factura_desde_comprobante(db, cuenta, datos, importe, c.fecha or h)
        else:
            f = db.scalar(facturas_visibles(user.id).where(Factura.id == int(ident)))
            if f is None:
                raise HTTPException(404, "No existe esa factura o no la podés ver.")
            importe = _monto_form(monto) or f.monto_vigente(c.fecha or h)
        ajustar_monto_estimado(f, importe)
        f.pagos.append(Pago(fecha=c.fecha or h, monto=importe, comprobante=c.archivo, usuario_id=user.id,
                            medio=_medio(datos)))
        db.delete(c)
        db.commit()
        return redirigir(request, "/correo")

    @router.post("/comprobantes/reintentar", response_class=HTMLResponse)
    def comprobantes_reintentar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        n = reintentar_comprobantes(db, user.id, hoy())
        db.commit()
        return pagina(request, db, user, aviso=f"Comprobantes asignados: {n}." if n else
                      "No pude asignar ninguno: mirá el motivo de cada uno.")

    @router.post("/comprobante/{cid}/borrar")
    def comprobante_borrar(request: Request, cid: int, user: Usuario = Depends(get_user),
                           db: Session = Depends(get_db)):
        c = comprobante_o_404(db, user, cid)
        if c.archivo:
            (settings.archivos_dir / c.archivo).unlink(missing_ok=True)
        db.delete(c)
        db.commit()
        return redirigir(request, "/correo")

    return router
