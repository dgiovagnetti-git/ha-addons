"""Cierre de mes y presupuesto: cuánto gastaste (tu parte) por propiedad, contra el presupuesto y contra el
mismo mes del año anterior llevado por inflación.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .indices import Serie, cargar_serie, sumar_meses
from .models import Factura, Presupuesto, Propiedad, Usuario, facturas_visibles
from .resumen_cuenta import fecha_periodo, importe, periodo_de

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
SIN_PROPIEDAD = 0


def nombre_mes(periodo: str) -> str:
    return f"{MESES[int(periodo[5:7]) - 1]} {periodo[:4]}"


def _pct(a: Decimal, b: Decimal | None) -> Decimal | None:
    return (a / b - 1) * 100 if b else None


@dataclass
class Grupo:
    propiedad_id: int
    nombre: str
    total: Decimal = Decimal(0)
    mi_parte: Decimal = Decimal(0)
    pendiente: Decimal = Decimal(0)  # tu parte de lo que falta pagar
    anterior: Decimal | None = None  # tu parte del mismo mes del año anterior
    anterior_real: Decimal | None = None  # lo mismo, en pesos del mes que se mira (IPC)
    presupuesto: Decimal | None = None
    facturas: list[Factura] = field(default_factory=list)

    @property
    def variacion(self) -> Decimal | None:
        return _pct(self.mi_parte, self.anterior)

    @property
    def variacion_real(self) -> Decimal | None:
        return _pct(self.mi_parte, self.anterior_real)

    @property
    def uso_presupuesto(self) -> Decimal | None:
        return self.mi_parte / self.presupuesto * 100 if self.presupuesto else None


@dataclass
class Cierre:
    periodo: str
    grupos: list[Grupo]
    total: Grupo
    inflacion: Decimal | None  # interanual del IPC para ese mes (o el último publicado)
    historia: list[tuple[str, Decimal]]  # (AAAA-MM, tu parte) de los 12 meses que terminan en este

    @property
    def nombre(self) -> str:
        return nombre_mes(self.periodo)


def _factor_ipc(ipc: Serie | None, periodo: str, base: str) -> Decimal | None:
    if not ipc or not ipc.valores:
        return None
    a, _ = ipc.valor(fecha_periodo(periodo))
    b, _ = ipc.valor(fecha_periodo(base))
    return a / b if a and b else None


def cerrar(facturas: list[Factura], usuario_id: str, periodo: str, hoy: date, ipc: Serie | None = None,
           presupuestos: dict[int, Decimal] | None = None) -> Cierre:
    """facturas: las que ve el usuario (al menos las de este período, las del año anterior y los últimos 12 meses)."""
    presupuestos = presupuestos or {}
    anterior = periodo_de(sumar_meses(fecha_periodo(periodo), -12))
    grupos: dict[int, Grupo] = {}
    anteriores: dict[int, Decimal] = defaultdict(Decimal)
    por_mes: dict[str, Decimal] = defaultdict(Decimal)
    desde = periodo_de(sumar_meses(fecha_periodo(periodo), -11))

    def parte(f: Factura, v: Decimal) -> Decimal:
        return v * f.cuenta.reparto.porcentaje_de(usuario_id) / 100

    for f in facturas:
        pid = f.cuenta.propiedad_id or SIN_PROPIEDAD
        v = importe(f, hoy)
        if desde <= f.periodo <= periodo:
            por_mes[f.periodo] += parte(f, v)
        if f.periodo == anterior:
            anteriores[pid] += parte(f, v)
        if f.periodo != periodo:
            continue
        g = grupos.get(pid)
        if g is None:
            nombre = f.cuenta.propiedad.nombre if f.cuenta.propiedad else "Sin propiedad"
            g = grupos[pid] = Grupo(pid, nombre)
        g.facturas.append(f)
        g.total += v
        g.mi_parte += parte(f, v)
        if not f.pagada:
            g.pendiente += parte(f, f.monto_vigente(hoy) - f.pagado)

    # Propiedades con presupuesto o con gasto el año anterior aunque este mes no tengan facturas
    for pid in set(presupuestos) | set(anteriores):
        if pid not in grupos and (presupuestos.get(pid) or anteriores.get(pid)):
            grupos[pid] = Grupo(pid, "")

    factor = _factor_ipc(ipc, periodo, anterior)
    total = Grupo(-1, "Total")
    for pid, g in grupos.items():
        g.presupuesto = presupuestos.get(pid)
        if pid in anteriores:
            g.anterior = anteriores[pid]
            g.anterior_real = g.anterior * factor if factor else None
        g.facturas.sort(key=lambda f: (f.cuenta.nombre, f.vencimiento))
        total.total += g.total
        total.mi_parte += g.mi_parte
        total.pendiente += g.pendiente
    if anteriores:
        total.anterior = sum(anteriores.values(), Decimal(0))
        total.anterior_real = total.anterior * factor if factor else None
    if presupuestos:
        total.presupuesto = sum(presupuestos.values(), Decimal(0)) or None

    inflacion = (factor - 1) * 100 if factor else None
    meses = [periodo_de(sumar_meses(fecha_periodo(periodo), -i)) for i in range(11, -1, -1)]
    historia = [(p, por_mes.get(p, Decimal(0))) for p in meses]
    orden = sorted(grupos.values(), key=lambda g: (g.propiedad_id == SIN_PROPIEDAD, -g.mi_parte, g.nombre))
    return Cierre(periodo, orden, total, inflacion, historia)


def facturas_para_cierre(db: Session, usuario_id: str, periodo: str) -> list[Factura]:
    desde = periodo_de(sumar_meses(fecha_periodo(periodo), -12))
    return list(db.scalars(facturas_visibles(usuario_id).where(Factura.periodo >= desde,
                                                                Factura.periodo <= periodo)))


def presupuestos_de(db: Session, usuario_id: str) -> dict[int, Decimal]:
    filas = db.scalars(select(Presupuesto).where(Presupuesto.usuario_id == usuario_id))
    return {p.propiedad_id: Decimal(p.monto) for p in filas if p.monto}


def texto_resumen(c: Cierre) -> str:
    """Mensaje corto para el aviso del 1.º de mes."""
    from .tareas import fmt_monto

    t = c.total
    partes = [f"Tu parte de {c.nombre}: {fmt_monto(t.mi_parte)}"]
    if t.anterior_real:
        partes.append(f"{t.variacion_real:+.0f} % real contra el año pasado".replace(".", ","))
    elif t.anterior:
        partes.append(f"{t.variacion:+.0f} % contra el año pasado".replace(".", ","))
    if t.presupuesto:
        partes.append(f"{t.uso_presupuesto:.0f} % del presupuesto")
    if t.pendiente:
        partes.append(f"falta pagar {fmt_monto(t.pendiente)}")
    return ". ".join([partes[0], ", ".join(partes[1:])]) + "." if len(partes) > 1 else partes[0] + "."


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy, a_decimal) -> APIRouter:
    router = APIRouter(prefix="/mes")

    def valido(p: str | None) -> str:
        h = hoy()
        if p and len(p) == 7 and p[4] == "-" and p[:4].isdigit() and p[5:].isdigit() and 1 <= int(p[5:]) <= 12:
            return p
        # Por defecto el mes anterior hasta el día 10 (el "cierre"), después el actual
        return periodo_de(sumar_meses(h.replace(day=1), -1) if h.day <= 10 else h)

    @router.get("", response_class=HTMLResponse)
    def ver(request: Request, mes: str | None = None, user: Usuario = Depends(get_user),
            db: Session = Depends(get_db)):
        periodo = valido(mes)
        pres = presupuestos_de(db, user.id)
        cierre = cerrar(facturas_para_cierre(db, user.id, periodo), user.id, periodo, hoy(),
                        cargar_serie(db, "IPC"), pres)
        propiedades = list(db.scalars(select(Propiedad).order_by(Propiedad.nombre)))
        nombres = {p.id: p.nombre for p in propiedades}
        for g in cierre.grupos:
            if not g.nombre:
                g.nombre = nombres.get(g.propiedad_id, "Sin propiedad")
        f = fecha_periodo(periodo)
        return render(request, "mes.html", user, cierre=cierre, periodo=periodo, propiedades=propiedades,
                      presupuestos=pres, sin_propiedad=SIN_PROPIEDAD, nombre_mes=nombre_mes,
                      mes_ant=periodo_de(sumar_meses(f, -1)), mes_sig=periodo_de(sumar_meses(f, 1)))

    @router.post("/presupuesto")
    async def guardar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        form = await request.form()
        for clave, valor in form.items():
            if not clave.startswith("p_"):
                continue
            pid = int(clave[2:])
            texto = str(valor).strip()
            monto = a_decimal(texto) if texto else Decimal(0)
            fila = db.get(Presupuesto, (user.id, pid))
            if monto <= 0:
                if fila:
                    db.delete(fila)
                continue
            if fila is None:
                db.add(Presupuesto(usuario_id=user.id, propiedad_id=pid, monto=monto))
            else:
                fila.monto = monto
        db.commit()
        mes = form.get("mes") or ""
        return redirigir(request, f"/mes?mes={mes}" if mes else "/mes")

    return router
