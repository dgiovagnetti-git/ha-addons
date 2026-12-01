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
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import lectores_mail as lm
from .config import Settings
from .models import CorreoConfig, Cuenta, Factura, MailLeido, Pago, Usuario, cuentas_visibles
from .tareas import enviar_notificacion, fmt_monto

log = logging.getLogger(__name__)

MESES_IMAP = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Resultados que no se vuelven a intentar. Los demás (sin_cuenta, error) se reintentan en cada lectura,
# así una cuenta cargada después recibe las facturas que ya habían llegado.
FINALES = {"factura", "pago", "repetido", "sin_factura", "ignorado"}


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
    partes_txt, partes_html, pdf = [], [], None
    for parte in msg.walk():
        if parte.is_multipart():
            continue
        tipo = parte.get_content_type()
        nombre = (parte.get_filename() or "").lower()
        if tipo == "application/pdf" or nombre.endswith(".pdf"):
            if pdf is None and con_pdf:
                pdf = parte.get_payload(decode=True)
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
    return Mail(mid, remitente, dest, asunto, fecha, texto, pdf, texto_pdf(pdf) if pdf else None)


# ---------- lectura → cuenta ----------


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _digitos(s: str) -> str:
    return re.sub(r"\D", "", s or "").lstrip("0")


def elegir_cuenta(cuentas: list[Cuenta], lectura: lm.Lectura) -> tuple[Cuenta | None, str]:
    """La cuenta de la lectura entre las del usuario, o None con el motivo."""
    claves = lm.CLAVES_CUENTA[lectura.proveedor]
    candidatas = [c for c in cuentas if c.activa and any(k in _norm(f"{c.proveedor} {c.alias}") for k in claves)]
    ids = {_norm(i) for i in lectura.identificadores if _norm(i)}
    nums = {_digitos(i) for i in lectura.identificadores if _digitos(i)}

    def coincide(c: Cuenta) -> bool:
        return bool((c.numero and (_norm(c.numero) in ids or (_digitos(c.numero) and _digitos(c.numero) in nums)))
                    or (c.alias and _norm(c.alias) in ids))

    exactas = [c for c in candidatas if coincide(c)]
    if len(exactas) == 1:
        return exactas[0], ""
    if len(exactas) > 1:
        return None, "Hay más de una cuenta con ese número o alias."
    libres = [c for c in candidatas if not c.numero]
    if len(candidatas) == 1 and libres:
        return libres[0], ""
    ref = ", ".join(lectura.identificadores) or "sin número en el mail"
    if not candidatas:
        return None, f"No hay una cuenta de {lectura.proveedor} ({ref})."
    return None, f"No sé a cuál cuenta de {lectura.proveedor} va. Cargá en la cuenta el número o alias: {ref}."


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
    if prov == "naranja":
        destino = cfg.destinatario_naranja.strip().lower()
        if not destino or destino not in mail.destinatarios:
            return [MailLeido(**base, resultado="ignorado",
                              detalle="Resumen de Naranja X para otra dirección (ver destinatario de Naranja).")]
    if not lecturas:
        return [MailLeido(**base, resultado="ignorado", detalle="El mail no trae monto ni vencimiento.")]

    cuentas = list(db.scalars(cuentas_visibles(cfg.usuario_id)))
    registros = []
    for lec in lecturas:
        cuenta, motivo = elegir_cuenta(cuentas, lec)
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
        f = Factura(
            cuenta_id=cuenta.id,
            periodo=lec.periodo or f"{lec.vencimiento.year:04d}-{lec.vencimiento.month:02d}",
            vencimiento=lec.vencimiento, monto=lec.monto,
            vencimiento_2=lec.vencimiento_2, monto_2=lec.monto_2,
            origen="mail", id_origen=clave, notas=lec.notas,
            archivo=_guardar_pdf(settings, mail.pdf) if lec.usa_pdf and mail.pdf else "",
        )
        db.add(f)
        db.flush()
        registros.append(MailLeido(
            **base, resultado="factura", factura_id=f.id,
            detalle=f"{cuenta.nombre}: {fmt_monto(lec.monto)}, vence {lec.vencimiento:%d/%m/%Y}."))
    return registros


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
        MailLeido.usuario_id == cfg.usuario_id, MailLeido.resultado.in_(FINALES))))
    res = {"leidos": 0, "facturas": 0, "pagos": 0, "sin_cuenta": 0}
    nuevas: list[str] = []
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
            orden = ["factura", "pago", "sin_cuenta", "sin_factura", "repetido", "error", "ignorado"]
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

    def pagina(request: Request, db: Session, user: Usuario, resultado=None, error=None):
        cfg = db.get(CorreoConfig, user.id)
        mails = list(db.scalars(select(MailLeido).where(MailLeido.usuario_id == user.id)
                                .order_by(MailLeido.fecha.desc().nulls_last(), MailLeido.id.desc()).limit(60)))
        return render(request, "correo.html", user, cfg=cfg, mails=mails, resultado=resultado, error=error,
                      remitentes=sorted(lm.REMITENTES))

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

    @router.post("/leer", response_class=HTMLResponse)
    def correo_leer(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cfg = db.get(CorreoConfig, user.id)
        if cfg is None or not cfg.usuario or not cfg.password:
            return pagina(request, db, user, error="Primero cargá la casilla y la contraseña de aplicación.")
        return pagina(request, db, user, resultado=leer_casilla(db, settings, cfg, hoy()))

    return router
