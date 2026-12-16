"""App web (FastAPI). Se usa a través del ingress de Home Assistant."""
from __future__ import annotations

import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import importar as imp
from .alquiler import proyectar
from .config import Settings, load_settings
from .indices import cargar_serie, sumar_meses
from .alertas import aumento, faltantes
from .correo import ajustar_monto_estimado, crear_router as crear_router_correo
from .exportar import crear_router as crear_router_exportar
from .ha import armar_ics, datos_calendario, estado_mes, sensores, token_de, url_calendario
from .mes import crear_router as crear_router_mes
from .vencimientos import crear_router as crear_router_vencimientos
from .inversiones import crear_router as crear_router_inversiones
from .anios import elegir_anios
from .graficos import Linea, lineas_svg, por_mes_del_anio
from .personal import crear_router as crear_router_personal
from .resumen_cuenta import fecha_periodo, importe, pagada_tarde, resumir
from .models import (
    FUENTES,
    INDICES,
    TIPOS_CUENTA,
    AvisoEnviado,
    CalendarioToken,
    Contrato,
    Cuenta,
    Factura,
    GastoFijo,
    MailLeido,
    Pago,
    Propiedad,
    Reparto,
    RepartoParte,
    Usuario,
    Vencimiento,
    cuentas_visibles,
    facturas_visibles,
    make_session_factory,
)
from .tareas import correr_tareas, facturas_para_alertas, fmt_monto, sensores_cada_hora

log = logging.getLogger("gestion_hogar")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

AQUI = Path(__file__).parent
EXTENSIONES = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
MAX_ARCHIVO = 15 * 1024 * 1024
IPS_INGRESS = {"172.30.32.2", "127.0.0.1"}


def crear_app(settings: Settings | None = None, iniciar_tareas: bool = True) -> FastAPI:
    settings = settings or load_settings()
    SessionLocal = make_session_factory(f"sqlite:///{settings.db_path}")
    scheduler = BackgroundScheduler(timezone=settings.tz)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if iniciar_tareas:
            scheduler.add_job(
                correr_tareas, "cron", hour=settings.hora_tareas, minute=0,
                args=[SessionLocal, settings], id="diarias", replace_existing=True,
            )
            # Una corrida al arrancar, en segundo plano
            scheduler.add_job(correr_tareas, args=[SessionLocal, settings], id="arranque")
            scheduler.add_job(sensores_cada_hora, "interval", hours=1, args=[SessionLocal, settings],
                              id="sensores", replace_existing=True)
            scheduler.start()
        yield
        if scheduler.running:
            scheduler.shutdown(wait=False)

    app = FastAPI(title="Gestión del Hogar", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=AQUI / "static"), name="static")
    templates = Jinja2Templates(directory=AQUI / "templates")
    templates.env.filters["monto"] = lambda x: "—" if x is None else fmt_monto(x)
    templates.env.filters["pct"] = lambda v, signo=False: (f"{v:+.1f}" if signo else f"{v:.1f}").replace(".", ",") + " %"
    templates.env.filters["fecha"] = lambda d: d.strftime("%d/%m/%Y") if d else ""

    # ---------- dependencias ----------

    def get_db():
        with SessionLocal() as s:
            yield s

    def hoy() -> date:
        return datetime.now(settings.tz).date()

    def get_user(request: Request, db: Session = Depends(get_db)) -> Usuario:
        uid = request.headers.get("X-Remote-User-Id")
        nombre = request.headers.get("X-Remote-User-Display-Name") or request.headers.get("X-Remote-User-Name")
        if not uid:
            if settings.dev_user:
                uid, nombre = settings.dev_user, settings.dev_user
            else:
                raise HTTPException(401, "Entrá desde Home Assistant (panel lateral).")
        elif not settings.dev_user and request.client and request.client.host not in IPS_INGRESS:
            raise HTTPException(403, "Solo se accede por el ingress de Home Assistant.")
        u = db.get(Usuario, uid)
        if u is None:
            u = Usuario(id=uid, nombre=nombre or uid)
            db.add(u)
            db.flush()
            # Cada usuario arranca con su reparto "solo yo"
            r = Reparto(nombre=f"Solo {u.nombre}")
            r.partes.append(RepartoParte(usuario_id=u.id, porcentaje=Decimal(100)))
            db.add(r)
            db.commit()
        elif nombre and u.nombre != nombre:
            u.nombre = nombre
            db.commit()
        return u

    def base(request: Request) -> str:
        return request.headers.get("X-Ingress-Path", "").rstrip("/")

    def render(request: Request, nombre: str, user: Usuario, **ctx) -> HTMLResponse:
        ctx.update(request=request, base=base(request), user=user, hoy=hoy())
        return templates.TemplateResponse(request, nombre, ctx)

    def redirigir(request: Request, ruta: str) -> RedirectResponse:
        return RedirectResponse(f"{base(request)}{ruta}", status_code=303)

    def factura_o_404(db: Session, user: Usuario, fid: int) -> Factura:
        f = db.scalar(facturas_visibles(user.id).where(Factura.id == fid))
        if f is None:
            raise HTTPException(404, "No existe o no la podés ver.")
        return f

    def cuenta_o_404(db: Session, user: Usuario, cid: int) -> Cuenta:
        c = db.scalar(cuentas_visibles(user.id).where(Cuenta.id == cid))
        if c is None:
            raise HTTPException(404, "No existe o no la podés ver.")
        return c

    def mis_repartos(db: Session, user: Usuario) -> list[Reparto]:
        return list(
            db.scalars(
                select(Reparto).join(RepartoParte).where(RepartoParte.usuario_id == user.id).order_by(Reparto.nombre)
            )
        )

    def reparto_propio(db: Session, user: Usuario, rid: int) -> Reparto:
        r = db.get(Reparto, rid)
        if r is None or not r.incluye(user.id):
            raise HTTPException(400, "Reparto inválido.")
        return r

    def guardar_archivo(up: UploadFile) -> str:
        ext = Path(up.filename or "").suffix.lower()
        if ext not in EXTENSIONES:
            raise HTTPException(400, f"Tipo de archivo no permitido ({ext}). Usá PDF o imagen.")
        datos = up.file.read(MAX_ARCHIVO + 1)
        if len(datos) > MAX_ARCHIVO:
            raise HTTPException(400, "El archivo supera los 15 MB.")
        nombre = f"{uuid.uuid4().hex}{ext}"
        (settings.archivos_dir / nombre).write_bytes(datos)
        return nombre

    def a_decimal(txt: str) -> Decimal:
        t = (txt or "").strip().replace("$", "").replace(" ", "")
        if "," in t:  # formato argentino 1.234,56
            t = t.replace(".", "").replace(",", ".")
        try:
            return Decimal(t)
        except InvalidOperation:
            raise HTTPException(400, f"Monto inválido: {txt}")

    def a_fecha(txt: str | None) -> date | None:
        return date.fromisoformat(txt) if txt else None

    # ---------- inicio ----------

    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        h = hoy()
        desde = sumar_meses(h, -3)
        facturas = list(db.scalars(facturas_visibles(user.id).where(Factura.vencimiento >= desde)))
        e = estado_mes(facturas, user.id, h)
        # Alertas: facturas que no llegaron y subas fuera de lo normal (solo de cuentas que ve el usuario)
        historia = [f for f in facturas_para_alertas(db, h) if f.cuenta.reparto.incluye(user.id)]
        ipc = cargar_serie(db, "IPC")
        por_cuenta: dict[int, list[Factura]] = {}
        for f in historia:
            por_cuenta.setdefault(f.cuenta_id, []).append(f)
        hace_un_mes = datetime.combine(sumar_meses(h, -1), datetime.min.time())
        recientes = [f for f in historia if not f.pagada or f.vencimiento >= sumar_meses(h, -1)
                     or (f.creada and f.creada >= hace_un_mes)]
        aumentos = [a for f in recientes
                    if (a := aumento(f, por_cuenta[f.cuenta_id], ipc, Decimal(settings.umbral_aumento)))]
        venc = list(db.scalars(select(Vencimiento).where(
            Vencimiento.usuario_id == user.id, Vencimiento.activo.is_(True),
            Vencimiento.fecha <= h + timedelta(days=45)).order_by(Vencimiento.fecha)))
        return render(
            request, "inicio.html", user,
            vencidas=e.vencidas, proximas=e.proximas[:15], total_mes=e.total_mes,
            mi_parte=e.mi_parte, pendiente_mes=e.pendiente_mes, periodo=e.periodo,
            faltantes=faltantes(historia, h), aumentos=aumentos, vencimientos=venc,
        )

    # ---------- facturas ----------

    @app.get("/facturas", response_class=HTMLResponse)
    def facturas(
        request: Request, mes: str = "", propiedad: str = "", estado: str = "",
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        h = hoy()
        mes = mes or f"{h.year:04d}-{h.month:02d}"
        q = facturas_visibles(user.id).where(Factura.periodo == mes).order_by(Factura.vencimiento)
        lista = list(db.scalars(q))
        if propiedad:
            lista = [f for f in lista if f.cuenta.propiedad_id == int(propiedad)]
        if estado:
            lista = [f for f in lista if f.estado(h) == estado]
        total = sum((f.monto_vigente(h) for f in lista), Decimal(0))
        mi_parte = sum((f.monto_vigente(h) * f.cuenta.reparto.porcentaje_de(user.id) / 100 for f in lista), Decimal(0))
        y, m = map(int, mes.split("-"))
        ant = sumar_meses(date(y, m, 1), -1)
        sig = sumar_meses(date(y, m, 1), 1)
        return render(
            request, "facturas.html", user, facturas=lista, mes=mes, total=total, mi_parte=mi_parte,
            propiedades=list(db.scalars(select(Propiedad).order_by(Propiedad.nombre))),
            propiedad=propiedad, estado=estado,
            mes_ant=f"{ant.year:04d}-{ant.month:02d}", mes_sig=f"{sig.year:04d}-{sig.month:02d}",
        )

    @app.get("/facturas/nueva", response_class=HTMLResponse)
    def factura_nueva(request: Request, cuenta: int | None = None, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cuentas = list(db.scalars(cuentas_visibles(user.id).where(Cuenta.activa.is_(True)).order_by(Cuenta.proveedor)))
        h = hoy()
        return render(request, "factura_form.html", user, factura=None, cuentas=cuentas,
                      cuenta_sel=cuenta, periodo=f"{h.year:04d}-{h.month:02d}")

    @app.post("/facturas")
    def factura_guardar(
        request: Request,
        id: int | None = Form(None), cuenta_id: int = Form(...), periodo: str = Form(...),
        vencimiento: str = Form(...), monto: str = Form(...),
        vencimiento_2: str = Form(""), monto_2: str = Form(""), notas: str = Form(""),
        archivo: UploadFile | None = File(None),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        cuenta_o_404(db, user, cuenta_id)
        f = factura_o_404(db, user, id) if id else Factura(origen="manual")
        f.cuenta_id = cuenta_id
        f.periodo = periodo[:7]
        f.vencimiento = date.fromisoformat(vencimiento)
        f.monto = a_decimal(monto)
        f.vencimiento_2 = a_fecha(vencimiento_2)
        f.monto_2 = a_decimal(monto_2) if monto_2.strip() else None
        f.notas = notas
        if archivo is not None and archivo.filename:
            f.archivo = guardar_archivo(archivo)
        if not id:
            db.add(f)
        db.commit()
        return redirigir(request, f"/facturas/{f.id}")

    @app.get("/facturas/{fid}", response_class=HTMLResponse)
    def factura_ver(request: Request, fid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        f = factura_o_404(db, user, fid)
        cuentas = list(db.scalars(cuentas_visibles(user.id).order_by(Cuenta.proveedor)))
        anteriores = list(db.scalars(select(Factura).where(Factura.cuenta_id == f.cuenta_id)))
        suba = aumento(f, anteriores, cargar_serie(db, "IPC"), Decimal(settings.umbral_aumento))
        return render(request, "factura.html", user, factura=f, cuentas=cuentas, suba=suba)

    @app.post("/facturas/{fid}/pagar")
    def factura_pagar(
        request: Request, fid: int, fecha: str = Form(...), monto: str = Form(...), medio: str = Form(""),
        comprobante: UploadFile | None = File(None),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        f = factura_o_404(db, user, fid)
        p = Pago(fecha=date.fromisoformat(fecha), monto=a_decimal(monto), medio=medio, usuario_id=user.id)
        if comprobante is not None and comprobante.filename:
            p.comprobante = guardar_archivo(comprobante)
        ajustar_monto_estimado(f, p.monto)
        f.pagos.append(p)
        db.commit()
        return redirigir(request, f"/facturas/{fid}")

    @app.post("/facturas/{fid}/borrar")
    def factura_borrar(request: Request, fid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        f = factura_o_404(db, user, fid)
        mes = f.periodo
        # Lo que apunta a la factura: avisos ya mandados y mails leídos (quedan, sin la factura)
        for a in db.scalars(select(AvisoEnviado).where(AvisoEnviado.factura_id == f.id)):
            db.delete(a)
        for m in db.scalars(select(MailLeido).where(MailLeido.factura_id == f.id)):
            m.factura_id = None
        db.delete(f)
        db.commit()
        return redirigir(request, f"/facturas?mes={mes}")

    @app.post("/pagos/{pid}/borrar")
    def pago_borrar(request: Request, pid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        p = db.get(Pago, pid)
        if p is None:
            raise HTTPException(404)
        factura_o_404(db, user, p.factura_id)
        fid = p.factura_id
        db.delete(p)
        db.commit()
        return redirigir(request, f"/facturas/{fid}")

    @app.get("/archivos/factura/{fid}")
    def archivo_factura(fid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        f = factura_o_404(db, user, fid)
        if not f.archivo:
            raise HTTPException(404)
        return FileResponse(settings.archivos_dir / f.archivo, filename=f"{f.cuenta.proveedor}-{f.periodo}{Path(f.archivo).suffix}")

    @app.get("/archivos/pago/{pid}")
    def archivo_pago(pid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        p = db.get(Pago, pid)
        if p is None or not p.comprobante:
            raise HTTPException(404)
        f = factura_o_404(db, user, p.factura_id)
        return FileResponse(settings.archivos_dir / p.comprobante,
                            filename=f"comprobante-{f.cuenta.proveedor}-{f.periodo}{Path(p.comprobante).suffix}")

    # ---------- cuentas ----------

    @app.get("/cuentas", response_class=HTMLResponse)
    def cuentas(request: Request, anios: str | None = None, user: Usuario = Depends(get_user),
                db: Session = Depends(get_db)):
        lista = list(db.scalars(cuentas_visibles(user.id).order_by(Cuenta.activa.desc(), Cuenta.proveedor)))
        h = hoy()
        facturas = list(db.scalars(facturas_visibles(user.id)))
        sel = elegir_anios(anios, {int(f.periodo[:4]) for f in facturas}, h.year)
        ultimo: dict[int, tuple[str, Decimal]] = {}
        total_anios: dict[int, Decimal] = {}
        for f in facturas:
            v = importe(f, h)
            u = ultimo.get(f.cuenta_id)
            if u is None or f.periodo > u[0]:
                ultimo[f.cuenta_id] = (f.periodo, v)
            elif f.periodo == u[0]:
                ultimo[f.cuenta_id] = (u[0], u[1] + v)
            if sel.incluye(int(f.periodo[:4])):
                total_anios[f.cuenta_id] = total_anios.get(f.cuenta_id, Decimal(0)) + v
        return render(request, "cuentas.html", user, cuentas=lista, ultimo=ultimo, total_anios=total_anios,
                      anios=sel, ruta="/cuentas")

    @app.get("/cuentas/nueva", response_class=HTMLResponse)
    @app.get("/cuentas/{cid}/editar", response_class=HTMLResponse)
    def cuenta_form(request: Request, cid: int | None = None, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        c = cuenta_o_404(db, user, cid) if cid else None
        return render(
            request, "cuenta_form.html", user, cuenta=c, tipos=TIPOS_CUENTA, fuentes=FUENTES,
            propiedades=list(db.scalars(select(Propiedad).order_by(Propiedad.nombre))),
            repartos=mis_repartos(db, user),
        )

    @app.get("/cuentas/{cid}", response_class=HTMLResponse)
    def cuenta_ver(request: Request, cid: int, anios: str | None = None, user: Usuario = Depends(get_user),
                   db: Session = Depends(get_db)):
        c = cuenta_o_404(db, user, cid)
        h = hoy()
        lista = list(db.scalars(
            facturas_visibles(user.id).where(Factura.cuenta_id == cid)
            .order_by(Factura.periodo.desc(), Factura.vencimiento.desc())
        ))
        pct = c.reparto.porcentaje_de(user.id)
        ipc = cargar_serie(db, "IPC")
        res = resumir(lista, h, pct, ipc)
        sel = elegir_anios(anios, {int(f.periodo[:4]) for f in lista}, h.year)
        if len(sel.elegidos) == 1:
            a = str(sel.elegidos[0])
            grafico = lineas_svg(
                [Linea("Monto del mes", [(fecha_periodo(p), v) for p, v in res.mensual if p.startswith(a)]),
                 Linea("En pesos de hoy (IPC)", [(fecha_periodo(p), v) for p, v in res.real if p.startswith(a)], True)],
                titulo=f"Evolución de {c.nombre} en {a}",
            )
        else:
            # Varios años: una línea por año, superpuestas mes a mes
            grafico = lineas_svg(
                [Linea(str(a), por_mes_del_anio([(fecha_periodo(p), v) for p, v in res.mensual if p.startswith(str(a))]))
                 for a in sel.elegidos],
                titulo=f"{c.nombre}: {sel.texto} mes a mes", solo_meses=True,
            )
        del_sel = [f for f in lista if sel.incluye(int(f.periodo[:4]))]
        fijos = list(db.scalars(select(GastoFijo).where(GastoFijo.cuenta_id == cid, GastoFijo.activo.is_(True))))
        contratos = list(db.scalars(select(Contrato).where(Contrato.cuenta_id == cid, Contrato.activo.is_(True))))
        return render(request, "cuenta.html", user, cuenta=c, facturas=lista, del_sel=del_sel, res=res, pct=pct,
                      anios=sel, ruta=f"/cuentas/{cid}",
                      grafico=grafico, fijos=fijos, contratos=contratos, importe=importe,
                      pagada_tarde=pagada_tarde)

    @app.post("/cuentas")
    def cuenta_guardar(
        request: Request, id: int | None = Form(None), proveedor: str = Form(...), tipo: str = Form("servicio"),
        propiedad_id: str = Form(""), numero: str = Form(""), alias: str = Form(""),
        reparto_id: int = Form(...), fuente: str = Form("manual"), activa: str = Form(""),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        reparto_propio(db, user, reparto_id)
        c = cuenta_o_404(db, user, id) if id else Cuenta()
        c.proveedor = proveedor.strip()
        c.tipo = tipo if tipo in TIPOS_CUENTA else "otro"
        c.propiedad_id = int(propiedad_id) if propiedad_id else None
        c.numero, c.alias = numero.strip(), alias.strip()
        c.reparto_id = reparto_id
        c.fuente = fuente if fuente in FUENTES else "manual"
        c.activa = bool(activa) if id else True
        if not id:
            db.add(c)
        db.commit()
        return redirigir(request, f"/cuentas/{c.id}")

    # ---------- propiedades ----------

    @app.get("/propiedades", response_class=HTMLResponse)
    def propiedades(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return render(request, "propiedades.html", user,
                      propiedades=list(db.scalars(select(Propiedad).order_by(Propiedad.nombre))))

    @app.post("/propiedades")
    def propiedad_guardar(
        request: Request, id: int | None = Form(None), nombre: str = Form(...), notas: str = Form(""),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        p = db.get(Propiedad, id) if id else Propiedad()
        if p is None:
            raise HTTPException(404)
        p.nombre, p.notas = nombre.strip(), notas
        if not id:
            db.add(p)
        db.commit()
        return redirigir(request, "/propiedades")

    # ---------- repartos ----------

    @app.get("/repartos", response_class=HTMLResponse)
    def repartos(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return render(request, "repartos.html", user, repartos=mis_repartos(db, user),
                      usuarios=list(db.scalars(select(Usuario).order_by(Usuario.nombre))))

    @app.post("/repartos")
    async def reparto_guardar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        form = await request.form()
        nombre = str(form.get("nombre", "")).strip()
        partes: dict[str, Decimal] = {}
        for clave, valor in form.items():
            if clave.startswith("pct_") and str(valor).strip():
                pct = a_decimal(str(valor))
                if pct > 0:
                    partes[clave[4:]] = pct
        if not nombre or not partes:
            raise HTTPException(400, "Poné un nombre y al menos un porcentaje.")
        if user.id not in partes:
            raise HTTPException(400, "Tenés que participar del reparto que creás.")
        if sum(partes.values()) != 100:
            raise HTTPException(400, f"Los porcentajes suman {sum(partes.values())}, tienen que sumar 100.")
        r = Reparto(nombre=nombre)
        for uid, pct in partes.items():
            if db.get(Usuario, uid) is None:
                raise HTTPException(400, "Usuario inválido.")
            r.partes.append(RepartoParte(usuario_id=uid, porcentaje=pct))
        db.add(r)
        db.commit()
        return redirigir(request, "/repartos")

    # ---------- gastos fijos ----------

    @app.get("/fijos", response_class=HTMLResponse)
    def fijos(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cuentas = list(db.scalars(cuentas_visibles(user.id).where(Cuenta.activa.is_(True)).order_by(Cuenta.proveedor)))
        ids = {c.id for c in cuentas}
        lista = [g for g in db.scalars(select(GastoFijo).order_by(GastoFijo.activo.desc())) if g.cuenta_id in ids]
        return render(request, "fijos.html", user, fijos=lista, cuentas=cuentas)

    @app.post("/fijos")
    def fijo_guardar(
        request: Request, cuenta_id: int = Form(...), monto: str = Form(...), dia_vencimiento: int = Form(10),
        desde: str = Form(...), hasta: str = Form(""),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        cuenta_o_404(db, user, cuenta_id)
        db.add(GastoFijo(cuenta_id=cuenta_id, monto=a_decimal(monto), dia_vencimiento=max(1, min(dia_vencimiento, 31)),
                         desde=date.fromisoformat(desde), hasta=a_fecha(hasta)))
        db.commit()
        return redirigir(request, "/fijos")

    @app.post("/fijos/{gid}/baja")
    def fijo_baja(request: Request, gid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        g = db.get(GastoFijo, gid)
        if g is None:
            raise HTTPException(404)
        cuenta_o_404(db, user, g.cuenta_id)
        g.activo = False
        db.commit()
        return redirigir(request, "/fijos")

    # ---------- alquileres ----------

    @app.get("/alquileres", response_class=HTMLResponse)
    def alquileres(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        cuentas = list(db.scalars(cuentas_visibles(user.id).where(Cuenta.tipo == "alquiler").order_by(Cuenta.proveedor)))
        ids = {c.id for c in cuentas}
        lista = [c for c in db.scalars(select(Contrato)) if c.cuenta_id in ids]
        return render(request, "alquileres.html", user, contratos=lista, cuentas=cuentas, indices=INDICES)

    @app.post("/alquileres")
    def contrato_guardar(
        request: Request, cuenta_id: int = Form(...), fecha_inicio: str = Form(...),
        duracion_meses: int = Form(36), monto_inicial: str = Form(...), indice: str = Form("ICL"),
        meses_actualizacion: int = Form(12), rezago_ipc: int = Form(1), dia_vencimiento: int = Form(10),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        cuenta_o_404(db, user, cuenta_id)
        if indice not in INDICES:
            raise HTTPException(400, "Índice inválido.")
        c = Contrato(
            cuenta_id=cuenta_id, fecha_inicio=date.fromisoformat(fecha_inicio),
            duracion_meses=max(1, duracion_meses), monto_inicial=a_decimal(monto_inicial), indice=indice,
            meses_actualizacion=max(1, meses_actualizacion), rezago_ipc=max(0, rezago_ipc),
            dia_vencimiento=max(1, min(dia_vencimiento, 31)),
        )
        db.add(c)
        db.commit()
        return redirigir(request, f"/alquileres/{c.id}")

    @app.get("/alquileres/{cid}", response_class=HTMLResponse)
    def contrato_ver(request: Request, cid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        c = db.get(Contrato, cid)
        if c is None:
            raise HTTPException(404)
        cuenta_o_404(db, user, c.cuenta_id)
        serie = cargar_serie(db, c.indice) if c.indice != "FIJO" else None
        tramos = proyectar(c.fecha_inicio, c.duracion_meses, c.monto_inicial, c.indice,
                           c.meses_actualizacion, serie, c.rezago_ipc)
        h = hoy()
        actual = next((t for t in tramos if t.desde <= h <= t.hasta), None)
        proximo = next((t for t in tramos if t.desde > h), None)
        return render(request, "contrato.html", user, contrato=c, tramos=tramos, actual=actual,
                      proximo=proximo, ultimo_dato=serie.ultima_fecha if serie else None)

    @app.post("/alquileres/{cid}/baja")
    def contrato_baja(request: Request, cid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        c = db.get(Contrato, cid)
        if c is None:
            raise HTTPException(404)
        cuenta_o_404(db, user, c.cuenta_id)
        c.activo = False
        db.commit()
        return redirigir(request, "/alquileres")

    # ---------- importar Excel ----------

    tmp_dir = settings.data_dir / "tmp"
    tmp_dir.mkdir(exist_ok=True)

    @app.get("/importar", response_class=HTMLResponse)
    def importar_form(request: Request, user: Usuario = Depends(get_user)):
        return render(request, "importar.html", user, columnas=None)

    @app.post("/importar", response_class=HTMLResponse)
    def importar_preview(
        request: Request, archivo: UploadFile = File(...), hoja: str = Form("Gastos"), anio: int = Form(...),
        user: Usuario = Depends(get_user), db: Session = Depends(get_db),
    ):
        contenido = archivo.file.read(MAX_ARCHIVO + 1)
        if len(contenido) > MAX_ARCHIVO:
            raise HTTPException(400, "El archivo supera los 15 MB.")
        try:
            columnas = imp.leer_hoja(contenido, hoja)
        except Exception as e:
            raise HTTPException(400, f"No pude leer el Excel: {e}")
        token = secrets.token_hex(12)
        (tmp_dir / f"{token}.xlsx").write_bytes(contenido)
        cuentas = list(db.scalars(cuentas_visibles(user.id).order_by(Cuenta.proveedor)))
        return render(request, "importar.html", user, columnas=columnas, token=token, hoja=hoja, anio=anio,
                      cuentas=cuentas, repartos=mis_repartos(db, user), adivinar=imp.adivinar_tipo)

    @app.post("/importar/confirmar")
    async def importar_confirmar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        form = await request.form()
        token = str(form.get("token", ""))
        if not token.isalnum():
            raise HTTPException(400)
        ruta = tmp_dir / f"{token}.xlsx"
        if not ruta.exists():
            raise HTTPException(400, "El archivo temporal venció; volvé a subirlo.")
        columnas = imp.leer_hoja(ruta.read_bytes(), str(form.get("hoja", "Gastos")))
        reparto_id = int(form.get("reparto_id"))
        reparto_propio(db, user, reparto_id)
        destino: dict[str, int | None] = {}
        for i, col in enumerate(columnas):
            v = str(form.get(f"col_{i}", "ignorar"))
            if v == "ignorar":
                continue
            if v == "nueva":
                destino[col.nombre] = None
            else:
                cuenta_o_404(db, user, int(v))
                destino[col.nombre] = int(v)
        n = imp.importar(db, columnas, int(form.get("anio")), destino, reparto_id, user.id)
        ruta.unlink(missing_ok=True)
        log.info("Importadas %s facturas del Excel", n)
        return redirigir(request, "/facturas")

    # ---------- perfil y tareas ----------

    def perfil_ctx(db: Session, user: Usuario) -> dict:
        fila = db.get(CalendarioToken, user.id)
        return dict(notify_defecto=settings.notify_service,
                    calendario=url_calendario(fila.token) if fila else None,
                    sensores=list(sensores(user, estado_mes([], user.id, hoy()), hoy())))

    @app.get("/perfil", response_class=HTMLResponse)
    def perfil(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return render(request, "perfil.html", user, resultado=None, **perfil_ctx(db, user))

    @app.post("/perfil/calendario")
    def perfil_calendario(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        token_de(db, user.id, nuevo=True)
        return redirigir(request, "/perfil#calendario")

    @app.get("/calendario/{token}.ics")
    def calendario(token: str, db: Session = Depends(get_db)):
        # Sin ingress: lo pide HA desde la red interna. La clave larga reemplaza al usuario.
        fila = db.scalar(select(CalendarioToken).where(CalendarioToken.token == token)) if len(token) >= 32 else None
        if fila is None:
            raise HTTPException(404)
        facturas, vs = datos_calendario(db, fila.usuario_id, hoy())
        return Response(armar_ics(facturas, vs, hoy(), datetime.now(UTC)), media_type="text/calendar; charset=utf-8")

    @app.post("/perfil")
    def perfil_guardar(request: Request, notify_service: str = Form(""), user: Usuario = Depends(get_user),
                       db: Session = Depends(get_db)):
        svc = notify_service.strip()
        if svc and not svc.startswith("notify."):
            raise HTTPException(400, "Tiene que empezar con notify., por ejemplo notify.mobile_app_mi_celular")
        user.notify_service = svc
        db.merge(user)
        db.commit()
        return redirigir(request, "/perfil")

    @app.post("/tareas", response_class=HTMLResponse)
    def tareas_ahora(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        res = correr_tareas(SessionLocal, settings)
        return render(request, "perfil.html", user, resultado=res, **perfil_ctx(db, user))

    app.include_router(crear_router_correo(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
    ))
    app.include_router(crear_router_personal(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
    ))
    app.include_router(crear_router_mes(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
        a_decimal=a_decimal,
    ))
    app.include_router(crear_router_exportar(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
    ))
    app.include_router(crear_router_vencimientos(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
        guardar_archivo=guardar_archivo,
    ))
    app.include_router(crear_router_inversiones(
        settings=settings, get_user=get_user, get_db=get_db, render=render, redirigir=redirigir, hoy=hoy,
    ))

    return app

