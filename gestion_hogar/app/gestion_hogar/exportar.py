"""Descargas en ZIP: los comprobantes de una propiedad en un mes (para rendir a la inmobiliaria) y el año entero
(facturas y comprobantes ordenados por propiedad y cuenta, con un resumen en CSV).
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Factura, Pago, Propiedad, Usuario, facturas_visibles
from .resumen_cuenta import periodo_de

SIN_PROPIEDAD = 0


def limpio(texto: str) -> str:
    """Nombre de archivo seguro y legible: sin barras ni caracteres raros."""
    t = re.sub(r"[^\w .,()+-]+", "-", texto, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip(" .-")[:100] or "archivo"


def _num(x: Decimal | None) -> str:
    return "" if x is None else f"{Decimal(x):.2f}".replace(".", ",")


@dataclass
class Item:
    factura: Factura
    pagos: list[Pago]  # los pagos que entran en la descarga


def elegir(facturas: list[Factura], propiedad_id: int | None, *, periodo: str | None = None,
           mes_pago: str | None = None, anio: int | None = None) -> list[Item]:
    """Filtra por propiedad (None = todas) y por período de la factura, mes de pago o año del período."""
    res = []
    for f in facturas:
        pid = f.cuenta.propiedad_id or SIN_PROPIEDAD
        if propiedad_id is not None and pid != propiedad_id:
            continue
        if periodo and f.periodo != periodo:
            continue
        if anio and not f.periodo.startswith(f"{anio:04d}-"):
            continue
        pagos = list(f.pagos)
        if mes_pago:
            pagos = [p for p in pagos if periodo_de(p.fecha) == mes_pago]
            if not pagos:
                continue
        res.append(Item(f, pagos))
    return sorted(res, key=lambda i: (i.factura.cuenta.nombre, i.factura.periodo, i.factura.vencimiento))


def armar_zip(items: list[Item], archivos_dir: Path, *, incluir_facturas: bool, carpetas: bool,
              hoy: date) -> tuple[bytes, int]:
    """Devuelve (zip, cantidad de archivos adjuntos). Siempre incluye resumen.csv."""
    buf = io.BytesIO()
    usados: set[str] = set()
    adjuntos = 0

    def nombre_unico(n: str) -> str:
        base, ext = (n.rsplit(".", 1) + [""])[:2]
        cand, i = n, 2
        while cand in usados:
            cand = f"{base} ({i}).{ext}" if ext else f"{base} ({i})"
            i += 1
        usados.add(cand)
        return cand

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        filas = io.StringIO()
        w = csv.writer(filas, delimiter=";")
        w.writerow(["Propiedad", "Cuenta", "Número", "Período", "Vencimiento", "Monto", "Pagado", "Fecha de pago",
                    "Medio", "Estado", "Factura", "Comprobante"])
        for it in items:
            f, c = it.factura, it.factura.cuenta
            prop = c.propiedad.nombre if c.propiedad else "Sin propiedad"
            carpeta = f"{limpio(prop)}/{limpio(c.proveedor + (' ' + c.alias if c.alias else ''))}/" if carpetas else ""
            prefijo = f"{f.periodo} {limpio(c.proveedor if carpetas else c.nombre)}"
            nombre_factura = ""
            if incluir_facturas and f.archivo and (archivos_dir / f.archivo).is_file():
                nombre_factura = nombre_unico(f"{carpeta}{prefijo} - factura{Path(f.archivo).suffix}")
                z.write(archivos_dir / f.archivo, nombre_factura)
                adjuntos += 1
            comprobantes = []
            for p in it.pagos:
                if p.comprobante and (archivos_dir / p.comprobante).is_file():
                    n = nombre_unico(f"{carpeta}{prefijo} - comprobante {p.fecha:%Y-%m-%d}{Path(p.comprobante).suffix}")
                    z.write(archivos_dir / p.comprobante, n)
                    comprobantes.append(n)
                    adjuntos += 1
            pagos = it.pagos or [None]
            for p in pagos:
                w.writerow([prop, c.nombre, c.numero, f.periodo, f.vencimiento.isoformat(), _num(f.monto),
                            _num(p.monto) if p else "", p.fecha.isoformat() if p else "", p.medio if p else "",
                            f.estado(hoy), nombre_factura, " | ".join(comprobantes)])
        # BOM: Excel abre bien los acentos
        z.writestr("resumen.csv", "﻿" + filas.getvalue())
    return buf.getvalue(), adjuntos


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy) -> APIRouter:
    router = APIRouter(prefix="/exportar")

    def visibles(db: Session, user: Usuario) -> list[Factura]:
        return list(db.scalars(facturas_visibles(user.id)))

    def propiedad(db: Session, pid: str | None) -> tuple[int | None, str]:
        if pid in (None, "", "todas"):
            return None, "todas"
        try:
            n = int(pid)
        except ValueError:
            raise HTTPException(400, "Propiedad inválida.")
        if n == SIN_PROPIEDAD:
            return n, "sin propiedad"
        p = db.get(Propiedad, n)
        if p is None:
            raise HTTPException(404, "No existe esa propiedad.")
        return n, p.nombre

    def descarga(datos: bytes, nombre: str) -> Response:
        return Response(datos, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}"'})

    @router.get("", response_class=HTMLResponse)
    def pagina(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        h = hoy()
        props = list(db.scalars(select(Propiedad).order_by(Propiedad.nombre)))
        anios = sorted({int(f.periodo[:4]) for f in visibles(db, user)} | {h.year}, reverse=True)
        return render(request, "exportar.html", user, propiedades=props, anios=anios, mes=periodo_de(h),
                      propiedad_sel=request.query_params.get("propiedad", ""), sin_propiedad=SIN_PROPIEDAD)

    @router.get("/comprobantes.zip")
    def comprobantes(request: Request, mes: str, propiedad_id: str = "", criterio: str = "periodo",
                     facturas: str = "", user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes or ""):
            raise HTTPException(400, "Mes inválido (AAAA-MM).")
        pid, nombre = propiedad(db, propiedad_id)
        if criterio == "pago":
            items = elegir(visibles(db, user), pid, mes_pago=mes)
        else:
            items = elegir(visibles(db, user), pid, periodo=mes)
        datos, _ = armar_zip(items, settings.archivos_dir, incluir_facturas=bool(facturas), carpetas=False,
                             hoy=hoy())
        return descarga(datos, f"comprobantes {limpio(nombre)} {mes}.zip")

    @router.get("/anio.zip")
    def anio(request: Request, anio: int, propiedad_id: str = "", user: Usuario = Depends(get_user),
             db: Session = Depends(get_db)):
        pid, nombre = propiedad(db, propiedad_id)
        items = elegir(visibles(db, user), pid, anio=anio)
        datos, _ = armar_zip(items, settings.archivos_dir, incluir_facturas=True, carpetas=True, hoy=hoy())
        return descarga(datos, f"hogar {anio} {limpio(nombre)}.zip")

    return router

