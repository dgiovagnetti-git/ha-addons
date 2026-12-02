"""Vencimientos que no son plata: VTV, seguro del auto, licencia, garantías, matafuegos.

Cada uno es de un usuario. Avisa unos días antes (los que elijas) y el día que vence. Al renovarlo, la fecha pasa
al próximo ciclo si se repite.
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .indices import sumar_meses
from .models import CATEGORIAS_VENCIMIENTO, Propiedad, Usuario, Vencimiento


def proxima_fecha(v: Vencimiento, hoy: date) -> date | None:
    """Fecha del próximo ciclo al renovar (al menos posterior a hoy), o None si no se repite."""
    if not v.repetir_meses:
        return None
    f = sumar_meses(v.fecha, v.repetir_meses)
    while f <= hoy:
        f = sumar_meses(f, v.repetir_meses)
    return f


def clave_aviso(v: Vencimiento, hoy: date) -> str | None:
    """Clave del aviso que toca mandar hoy (para no repetirlo), o None."""
    dias = (v.fecha - hoy).days
    if dias == 0:
        return f"venc:{v.id}:{v.fecha.isoformat()}:hoy"
    if v.dias_aviso and dias == v.dias_aviso:
        return f"venc:{v.id}:{v.fecha.isoformat()}:{dias}d"
    if dias == -1:
        return f"venc:{v.id}:{v.fecha.isoformat()}:vencido"
    return None


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy, guardar_archivo) -> APIRouter:
    router = APIRouter(prefix="/vencimientos")

    def propio(db: Session, user: Usuario, vid: int) -> Vencimiento:
        v = db.get(Vencimiento, vid)
        if v is None or v.usuario_id != user.id:
            raise HTTPException(404, "No existe o no es tuyo.")
        return v

    @router.get("", response_class=HTMLResponse)
    def lista(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        vs = list(db.scalars(select(Vencimiento).where(Vencimiento.usuario_id == user.id)
                             .order_by(Vencimiento.activo.desc(), Vencimiento.fecha)))
        props = list(db.scalars(select(Propiedad).order_by(Propiedad.nombre)))
        return render(request, "vencimientos.html", user, activos=[v for v in vs if v.activo],
                      bajas=[v for v in vs if not v.activo], propiedades=props, categorias=CATEGORIAS_VENCIMIENTO)

    @router.post("")
    def crear(request: Request, titulo: str = Form(...), categoria: str = Form("otro"), fecha: str = Form(...),
              repetir_meses: int = Form(0), dias_aviso: int = Form(15), propiedad_id: str = Form(""),
              notas: str = Form(""), archivo: UploadFile | None = File(None),
              user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        if categoria not in CATEGORIAS_VENCIMIENTO:
            raise HTTPException(400, "Categoría inválida.")
        if not 0 <= repetir_meses <= 240 or not 0 <= dias_aviso <= 365:
            raise HTTPException(400, "Revisá cada cuánto se repite y los días de aviso.")
        v = Vencimiento(usuario_id=user.id, titulo=titulo.strip()[:160], categoria=categoria,
                        fecha=date.fromisoformat(fecha), repetir_meses=repetir_meses, dias_aviso=dias_aviso,
                        propiedad_id=int(propiedad_id) if propiedad_id else None, notas=notas.strip())
        if archivo is not None and archivo.filename:
            v.archivo = guardar_archivo(archivo)
        db.add(v)
        db.commit()
        return redirigir(request, "/vencimientos")

    @router.post("/{vid}/renovar")
    def renovar(request: Request, vid: int, fecha: str = Form(""), archivo: UploadFile | None = File(None),
                user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        v = propio(db, user, vid)
        nueva = date.fromisoformat(fecha) if fecha else proxima_fecha(v, hoy())
        if nueva is None:
            raise HTTPException(400, "No se repite: indicá la nueva fecha de vencimiento.")
        v.fecha = nueva
        v.activo = True
        if archivo is not None and archivo.filename:
            v.archivo = guardar_archivo(archivo)
        db.commit()
        return redirigir(request, "/vencimientos")

    @router.post("/{vid}/baja")
    def baja(request: Request, vid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        v = propio(db, user, vid)
        v.activo = not v.activo
        db.commit()
        return redirigir(request, "/vencimientos")

    @router.post("/{vid}/borrar")
    def borrar(request: Request, vid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        v = propio(db, user, vid)
        if v.archivo:
            (settings.archivos_dir / v.archivo).unlink(missing_ok=True)
        db.delete(v)
        db.commit()
        return redirigir(request, "/vencimientos")

    @router.get("/{vid}/archivo")
    def ver_archivo(vid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        v = propio(db, user, vid)
        ruta = settings.archivos_dir / v.archivo if v.archivo else None
        if not ruta or not ruta.is_file():
            raise HTTPException(404, "Sin archivo.")
        return FileResponse(ruta)

    return router
