"""Sección "Personal": recibos de sueldo, tarjetas, dólar y gráficos. Cada usuario ve solo lo suyo."""
from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import f572 as f572mod
from . import ganancias as gan
from . import recibos as rec
from . import tarjetas as tj
from .dolar import NOMBRES as NOMBRES_DOLAR
from .dolar import actualizar_dolar
from .anios import elegir_anios
from .graficos import Linea, lineas_svg
from .indices import Serie, cargar_serie, sumar_meses
from .models import (
    Cuenta,
    DeduccionGanancias,
    Factura,
    GananciasConfig,
    ReciboConcepto,
    ReciboSueldo,
    Usuario,
    cuentas_visibles,
    facturas_visibles,
)

log = logging.getLogger(__name__)
MAX_PDF = 10 * 1024 * 1024


def sueldo_basico(r: ReciboSueldo) -> Decimal | None:
    """Sueldo del mes llevado a 30 días: concepto de sueldo por días trabajados (sin vacaciones ni extras)."""
    for c in r.conceptos:
        if c.clase == "haber" and (c.codigo == "0100" or c.descripcion.lower().startswith("sueldo")):
            if c.cantidad and 0 < c.cantidad <= 31:
                return (Decimal(c.monto) * 30 / Decimal(c.cantidad)).quantize(Decimal("0.01"))
            return Decimal(c.monto)
    return None


def valor_cercano(serie: Serie, f: date, dias: int = 7) -> Decimal | None:
    return serie.exacto_o_anterior(f, dias)


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy) -> APIRouter:
    router = APIRouter(prefix="/personal")
    dir_recibos = settings.archivos_dir / "recibos"

    def mis_recibos(db: Session, user: Usuario) -> list[ReciboSueldo]:
        return list(
            db.scalars(
                select(ReciboSueldo)
                .where(ReciboSueldo.usuario_id == user.id)
                .order_by(ReciboSueldo.periodo, ReciboSueldo.tipo)
            )
        )

    def recibo_o_404(db: Session, user: Usuario, rid: int) -> ReciboSueldo:
        r = db.get(ReciboSueldo, rid)
        if r is None or r.usuario_id != user.id:
            raise HTTPException(404, "No existe o no lo podés ver.")
        return r

    def mis_tarjetas(db: Session, user: Usuario) -> list[Cuenta]:
        return list(db.scalars(cuentas_visibles(user.id).where(Cuenta.tipo == "tarjeta").order_by(Cuenta.proveedor)))

    def resumenes_tarjeta(db: Session, user: Usuario, desde: date) -> list[Factura]:
        return list(
            db.scalars(
                facturas_visibles(user.id)
                .where(Cuenta.tipo == "tarjeta", Factura.vencimiento >= desde)
                .order_by(Factura.vencimiento)
            )
        )

    # ---------- inicio ----------

    @router.get("", response_class=HTMLResponse)
    def inicio(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        h = hoy()
        resumenes = resumenes_tarjeta(db, user, sumar_meses(h, -1))
        abiertos = [f for f in resumenes if not f.pagada]
        recibos = mis_recibos(db, user)
        mensuales = [r for r in recibos if r.tipo == "mensual"]
        mep = cargar_serie(db, "USD_MEP")
        return render(
            request, "personal_inicio.html", user,
            abiertos=abiertos, ultimo=mensuales[-1] if mensuales else None,
            total_tarjetas=sum((f.monto_vigente(h) for f in abiertos), Decimal(0)),
            mep=mep.valores[-1] if mep.valores else None, mep_fecha=mep.ultima_fecha,
        )

    # ---------- recibos ----------

    @router.get("/recibos", response_class=HTMLResponse)
    def recibos(request: Request, anio: int | None = None, user: Usuario = Depends(get_user),
                db: Session = Depends(get_db)):
        todos = mis_recibos(db, user)
        anios = sorted({int(r.periodo[:4]) for r in todos}, reverse=True)
        anio = anio or (anios[0] if anios else hoy().year)
        del_anio = [r for r in todos if int(r.periodo[:4]) == anio]
        totales = {
            k: sum((getattr(r, k) for r in del_anio), Decimal(0))
            for k in ("haberes", "aportes", "ganancias", "otros_descuentos", "neto")
        }
        return render(request, "personal_recibos.html", user, recibos=del_anio, anio=anio, anios=anios,
                      totales=totales, resultado=None)

    @router.post("/recibos", response_class=HTMLResponse)
    def recibos_subir(request: Request, archivos: list[UploadFile] = File(...), reemplazar: str = Form(""),
                      user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        dir_recibos.mkdir(parents=True, exist_ok=True)
        resultado = []
        for up in archivos:
            nombre = up.filename or "recibo.pdf"
            datos = up.file.read(MAX_PDF + 1)
            if Path(nombre).suffix.lower() != ".pdf" or len(datos) > MAX_PDF:
                resultado.append((nombre, "error", "Tiene que ser un PDF de hasta 10 MB."))
                continue
            try:
                r = rec.leer_pdf(datos)
            except rec.ReciboIlegible as e:
                resultado.append((nombre, "error", str(e)))
                continue
            etiqueta = f"{r.periodo}{' SAC' if r.tipo == 'sac' else ''}"
            existente = db.scalar(select(ReciboSueldo).where(
                ReciboSueldo.usuario_id == user.id, ReciboSueldo.periodo == r.periodo, ReciboSueldo.tipo == r.tipo))
            if existente and not reemplazar:
                resultado.append((nombre, "repetido", f"Ya estaba el recibo de {etiqueta}."))
                continue
            if existente:
                if existente.archivo:
                    (dir_recibos / existente.archivo).unlink(missing_ok=True)
                db.delete(existente)
                db.flush()
            archivo = f"{uuid.uuid4().hex}.pdf"
            (dir_recibos / archivo).write_bytes(datos)
            fila = ReciboSueldo(
                usuario_id=user.id, periodo=r.periodo, tipo=r.tipo, fecha_pago=r.fecha_pago,
                haberes=r.haberes, aportes=r.aportes, ganancias=r.ganancias,
                otros_descuentos=r.total("descuento"), neto=r.neto, archivo=archivo,
            )
            fila.conceptos = [
                ReciboConcepto(codigo=c.codigo, descripcion=c.descripcion[:120], clase=c.clase,
                               cantidad=c.cantidad, base=c.base, monto=c.monto)
                for c in r.conceptos
            ]
            db.add(fila)
            db.commit()
            aviso = "" if r.cuadra else f" Ojo: el neto calculado no coincide con el impreso ({r.neto_impreso})."
            resultado.append((nombre, "ok", f"Cargado {etiqueta}.{aviso}"))
        todos = mis_recibos(db, user)
        anios = sorted({int(x.periodo[:4]) for x in todos}, reverse=True)
        anio = anios[0] if anios else hoy().year
        del_anio = [x for x in todos if int(x.periodo[:4]) == anio]
        totales = {k: sum((getattr(x, k) for x in del_anio), Decimal(0))
                   for k in ("haberes", "aportes", "ganancias", "otros_descuentos", "neto")}
        return render(request, "personal_recibos.html", user, recibos=del_anio, anio=anio, anios=anios,
                      totales=totales, resultado=resultado)

    @router.get("/recibos/{rid}", response_class=HTMLResponse)
    def recibo(request: Request, rid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return render(request, "personal_recibo.html", user, r=recibo_o_404(db, user, rid))

    @router.get("/recibos/{rid}/pdf")
    def recibo_pdf(rid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        r = recibo_o_404(db, user, rid)
        ruta = dir_recibos / r.archivo
        if not r.archivo or not ruta.exists():
            raise HTTPException(404, "El PDF no está.")
        return FileResponse(ruta, media_type="application/pdf", filename=f"recibo-{r.periodo}-{r.tipo}.pdf")

    @router.post("/recibos/{rid}/borrar")
    def recibo_borrar(request: Request, rid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        r = recibo_o_404(db, user, rid)
        if r.archivo:
            (dir_recibos / r.archivo).unlink(missing_ok=True)
        db.delete(r)
        db.commit()
        return redirigir(request, "/personal/recibos")

    # ---------- tarjetas ----------

    @router.get("/tarjetas", response_class=HTMLResponse)
    def tarjetas(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        h = hoy()
        return render(request, "personal_tarjetas.html", user, cuentas=mis_tarjetas(db, user),
                      resumenes=list(reversed(resumenes_tarjeta(db, user, sumar_meses(h, -6)))), error=None)

    @router.post("/tarjetas/mail", response_class=HTMLResponse)
    def tarjetas_mail(request: Request, cuenta_id: int = Form(...), texto: str = Form(...),
                      user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cuenta = db.scalar(cuentas_visibles(user.id).where(Cuenta.id == cuenta_id, Cuenta.tipo == "tarjeta"))
        if cuenta is None:
            raise HTTPException(404, "No existe esa tarjeta o no la podés ver.")
        r = tj.leer(texto)
        if r is None:
            h = hoy()
            return render(request, "personal_tarjetas.html", user, cuentas=mis_tarjetas(db, user),
                          resumenes=list(reversed(resumenes_tarjeta(db, user, sumar_meses(h, -6)))),
                          error="No reconocí el resumen. Pegá el texto completo del mail.")
        clave = f"tarjeta:{cuenta.id}:{r.vencimiento.isoformat()}"
        notas = []
        if r.total_usd:
            notas.append(f"Saldo en dólares: US$ {r.total_usd}")
        if r.minimo is not None:
            notas.append(f"Pago mínimo: {r.minimo}")
        f = db.scalar(select(Factura).where(Factura.id_origen == clave))
        if f is None:
            f = Factura(cuenta_id=cuenta.id, origen="mail", id_origen=clave)
            db.add(f)
        f.periodo = f"{r.vencimiento.year:04d}-{r.vencimiento.month:02d}"
        f.vencimiento = r.vencimiento
        f.monto = r.total_ars
        f.notas = " · ".join(notas)
        db.commit()
        return redirigir(request, "/personal/tarjetas")

    # ---------- gráficos ----------

    @router.get("/graficos", response_class=HTMLResponse)
    def graficos(request: Request, anios: str | None = None, user: Usuario = Depends(get_user),
                 db: Session = Depends(get_db)):
        todos_mensuales = [r for r in mis_recibos(db, user) if r.tipo == "mensual"]
        sel = elegir_anios(anios, {int(r.periodo[:4]) for r in todos_mensuales}, hoy().year)
        # Los gráficos muestran solo los años elegidos (la base 100 es el primer recibo de esos años)
        mensuales = [r for r in todos_mensuales if sel.incluye(int(r.periodo[:4]))]
        ipc = cargar_serie(db, "IPC")
        mep = cargar_serie(db, "USD_MEP")

        # Sueldo básico (a 30 días) vs inflación, base 100 en el primer recibo
        basico, inflacion, real = [], [], []
        base_b = base_i = None
        ultimo_ipc = None
        for r in mensuales:
            b = sueldo_basico(r)
            f = date(int(r.periodo[:4]), int(r.periodo[5:7]), 1)
            i, _est = ipc.valor(f) if ipc.valores else (None, False)
            if b is None:
                continue
            if base_b is None:
                base_b, base_i = b, i
            basico.append((f, b * 100 / base_b))
            if i is not None and base_i:
                inflacion.append((f, i * 100 / base_i))
                ultimo_ipc = i
        # Neto nominal y real (en pesos del último recibo)
        nominal = [(r.fecha_referencia, r.neto) for r in mensuales]
        if ultimo_ipc:
            for r in mensuales:
                i, _ = ipc.valor(date(int(r.periodo[:4]), int(r.periodo[5:7]), 1))
                if i:
                    real.append((r.fecha_referencia, r.neto * ultimo_ipc / i))
        en_usd = []
        for r in mensuales:
            v = valor_cercano(mep, r.fecha_referencia) if mep.valores else None
            if v:
                en_usd.append((r.fecha_referencia, r.neto / v))
        dolares = [
            Linea(NOMBRES_DOLAR[k], [(f, v) for f, v in zip(s.fechas, s.valores) if sel.incluye(f.year)])
            for k in ("USD_OFICIAL", "USD_MEP", "USD_BLUE")
            for s in [cargar_serie(db, k)]
        ]
        # Año en curso: inflación acumulada vs aumento acumulado, solo porcentajes (para compartir)
        anio = sel.elegidos[0]
        mensuales_anual = [r for r in todos_mensuales if int(r.periodo[:4]) <= anio]
        previos = [r for r in mensuales_anual if int(r.periodo[:4]) < anio and sueldo_basico(r)]
        del_anio = [r for r in mensuales_anual if int(r.periodo[:4]) == anio and sueldo_basico(r)]
        anual_ipc, anual_aumento = [], []
        base_anual = sueldo_basico(previos[-1]) if previos else (sueldo_basico(del_anio[0]) if del_anio else None)
        ipc_dic = ipc.exacto_o_anterior(date(anio - 1, 12, 1), 0) if ipc.valores else None
        if base_anual and ipc_dic:
            anual_ipc.append((date(anio - 1, 12, 1), Decimal(0)))
            anual_aumento.append((date(anio - 1, 12, 1), Decimal(0)))
            for r in del_anio:
                f = date(anio, int(r.periodo[5:7]), 1)
                anual_aumento.append((f, (sueldo_basico(r) / base_anual - 1) * 100))
            for m in range(1, 13):
                v = ipc.exacto_o_anterior(date(anio, m, 1), 0)
                if v is not None:
                    anual_ipc.append((date(anio, m, 1), (v / ipc_dic - 1) * 100))
        anual = None
        if len(anual_ipc) > 1 and len(anual_aumento) > 1:
            anual = {"ipc": anual_ipc[-1][1], "aumento": anual_aumento[-1][1],
                     "base_supuesta": not previos, "anio": anio}
        # Variación del básico contra la inflación
        variacion = None
        if len(basico) > 1 and len(inflacion) > 1:
            variacion = {
                "desde": basico[0][0], "hasta": basico[-1][0],
                "sueldo": basico[-1][1] - 100, "ipc": inflacion[-1][1] - 100,
            }
        return render(
            request, "personal_graficos.html", user,
            g_basico=lineas_svg([Linea("Sueldo básico", basico), Linea("Inflación (IPC)", inflacion, True)],
                                titulo="Sueldo básico vs inflación"),
            g_neto=lineas_svg([Linea("Neto", nominal), Linea("Neto real (pesos de hoy)", real, True)],
                              titulo="Sueldo neto nominal y real"),
            g_usd=lineas_svg([Linea("Neto en US$ MEP", en_usd)], titulo="Sueldo neto en dólares MEP"),
            g_dolar=lineas_svg(dolares, titulo="Dólar oficial, MEP y blue"),
            g_anual=lineas_svg([Linea("Inflación acumulada (%)", anual_ipc, True),
                                Linea("Aumento acumulado (%)", anual_aumento)],
                               titulo="Inflación acumulada vs aumento acumulado"),
            anual=anual, variacion=variacion, hay_recibos=bool(todos_mensuales),
            anios=sel, ruta="/personal/graficos",
        )

    # ---------- ganancias ----------

    def config_ganancias(db: Session, user: Usuario, anio: int) -> GananciasConfig:
        c = db.get(GananciasConfig, (user.id, anio))
        if c is None:
            c = GananciasConfig(usuario_id=user.id, anio=anio, conyuge=False, hijos=0, codigos_exentos="")
        return c

    @router.get("/ganancias", response_class=HTMLResponse)
    def ganancias(request: Request, anio: int | None = None, user: Usuario = Depends(get_user),
                  db: Session = Depends(get_db)):
        h = hoy()
        anio = anio or h.year
        tabla = gan.tabla_para(anio)
        cfg = config_ganancias(db, user, anio)
        recibos = [r for r in mis_recibos(db, user) if int(r.periodo[:4]) == anio]
        deducciones = list(db.scalars(select(DeduccionGanancias).where(
            DeduccionGanancias.usuario_id == user.id, DeduccionGanancias.anio == anio).order_by(DeduccionGanancias.id)))
        # Conceptos de haberes del año, para marcar los que no pagan Ganancias
        conceptos: dict[str, str] = {}
        for r in recibos:
            for c in r.conceptos:
                if c.clase == "haber":
                    conceptos.setdefault(c.codigo, c.descripcion)
        ctx = dict(anio=anio, tabla=tabla, cfg=cfg, deducciones=deducciones, rubros=gan.RUBROS,
                   conceptos=sorted(conceptos.items()), est=None, proy=None)
        if tabla and recibos:
            proy = gan.proyectar_anio(recibos, anio, exentos=cfg.exentos)
            # Una entrada por deducción cargada; los topes se aplican sobre el total del rubro
            montos: dict[str, Decimal] = {}
            for d in deducciones:
                montos[d.rubro] = montos.get(d.rubro, Decimal(0)) + Decimal(d.monto)
            est = gan.estimar(tabla, proy.bruto, proy.aportes, montos, cfg.conyuge, cfg.hijos)
            por_rubro = {a.rubro.clave: a for a in est.deducciones}
            ctx["filas"] = [(d, por_rubro[d.rubro]) for d in deducciones]
            meses = max(int(p[5:7]) for p in proy.meses_reales) if proy.meses_reales else 0
            parcial = gan.proyectar_anio(recibos, anio, ultimo_mes=meses, exentos=cfg.exentos)
            a_la_fecha = gan.impuesto_a_la_fecha(tabla, est, parcial.bruto, parcial.aportes, meses)
            ctx.update(
                est=est, proy=proy, meses=meses, a_la_fecha=a_la_fecha,
                falta=est.impuesto - proy.retenido,
                ahorro_100k=est.ahorro_por(Decimal(100000)),
                desactualizada=anio not in gan.TABLAS,
            )
        return render(request, "personal_ganancias.html", user, **ctx)

    @router.post("/ganancias/config")
    async def ganancias_config(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        form = await request.form()
        anio = int(form.get("anio", hoy().year))
        cfg = config_ganancias(db, user, anio)
        cfg.conyuge = form.get("conyuge") == "1"
        try:
            cfg.hijos = max(0, min(int(form.get("hijos") or 0), 20))
        except ValueError:
            raise HTTPException(400, "Cantidad de hijos inválida.")
        cfg.codigos_exentos = ",".join(sorted(str(c).upper()[:8] for c in form.getlist("exento")))
        db.merge(cfg)
        db.commit()
        return redirigir(request, f"/personal/ganancias?anio={anio}")

    @router.post("/ganancias/deducciones")
    def ganancias_deduccion(request: Request, anio: int = Form(...), rubro: str = Form(...), monto: str = Form(...),
                            notas: str = Form(""), user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        if rubro not in gan.RUBROS:
            raise HTTPException(400, "Rubro inválido.")
        t = monto.strip().replace("$", "").replace(" ", "")
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        try:
            valor = Decimal(t)
        except Exception:
            raise HTTPException(400, f"Monto inválido: {monto}")
        if valor <= 0:
            raise HTTPException(400, "El monto tiene que ser mayor a cero.")
        db.add(DeduccionGanancias(usuario_id=user.id, anio=anio, rubro=rubro, monto=valor, notas=notas.strip()[:200]))
        db.commit()
        return redirigir(request, f"/personal/ganancias?anio={anio}")

    @router.post("/ganancias/f572")
    def ganancias_f572(request: Request, archivo: UploadFile = File(...), user: Usuario = Depends(get_user),
                       db: Session = Depends(get_db)):
        datos = archivo.file.read(MAX_PDF + 1)
        if Path(archivo.filename or "").suffix.lower() != ".pdf" or len(datos) > MAX_PDF:
            raise HTTPException(400, "Subí el PDF del F.572 Web (hasta 10 MB).")
        try:
            f = f572mod.leer_pdf(datos)
        except f572mod.F572Ilegible as e:
            raise HTTPException(400, str(e))
        # Reemplaza lo importado antes de un F.572 del mismo año; lo cargado a mano queda
        for d in db.scalars(select(DeduccionGanancias).where(
                DeduccionGanancias.usuario_id == user.id, DeduccionGanancias.anio == f.anio,
                DeduccionGanancias.notas.like("F.572%"))):
            db.delete(d)
        etiqueta = f"F.572{' del ' + f.fecha if f.fecha else ''}"
        for r in f.rubros:
            db.add(DeduccionGanancias(usuario_id=user.id, anio=f.anio, rubro=r.rubro, monto=r.monto,
                                      notas=f"{etiqueta}: {r.nombre}"[:200]))
        db.commit()
        return redirigir(request, f"/personal/ganancias?anio={f.anio}")

    @router.post("/ganancias/deducciones/{did}/borrar")
    def ganancias_deduccion_borrar(request: Request, did: int, user: Usuario = Depends(get_user),
                                   db: Session = Depends(get_db)):
        d = db.get(DeduccionGanancias, did)
        if d is None or d.usuario_id != user.id:
            raise HTTPException(404, "No existe o no la podés ver.")
        anio = d.anio
        db.delete(d)
        db.commit()
        return redirigir(request, f"/personal/ganancias?anio={anio}")

    @router.post("/dolar/actualizar")
    def dolar_actualizar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        res = actualizar_dolar(db)
        log.info("Dólar actualizado a pedido de %s: %s", user.id, res)
        return redirigir(request, "/personal/graficos")

    return router
