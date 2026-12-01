"""Inversiones: registro de compras y ventas, tenencia, resultado realizado y no realizado.

El costo se lleva por precio promedio ponderado (PPP) por activo y moneda: la comisión de la compra suma al
costo y la de la venta resta a lo cobrado. Los bonos cotizan cada 100 nominales.

Precios de mercado: data912 (https://data912.com/live/arg_stocks, arg_cedears, arg_bonds), público y sin
clave. Cada endpoint devuelve una lista de {"symbol", "c" (último), "px_bid", "px_ask", …}. La especie en
dólares MEP lleva una "D" al final (AL30D, AAPLD). La app no opera: no manda órdenes a ningún broker.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .indices import cargar_serie
from .models import OperacionInversion, PrecioActivo, Usuario

log = logging.getLogger(__name__)

CLASES = {"accion": "Acción", "cedear": "CEDEAR", "bono": "Bono / ON", "fci": "FCI", "otro": "Otro"}
MONEDAS = ["ARS", "USD"]
URL_MERCADO = "https://data912.com/live/{panel}"
PANELES = ["arg_stocks", "arg_cedears", "arg_bonds"]
CERO = Decimal(0)


class OperacionInvalida(ValueError):
    pass


def factor(clase: str) -> Decimal:
    """Los bonos cotizan cada 100 nominales."""
    return Decimal(100) if clase == "bono" else Decimal(1)


def a_decimal(txt: str | Decimal | int | float | None, campo: str = "valor") -> Decimal:
    if isinstance(txt, Decimal):
        return txt
    t = str(txt or "").strip().replace("$", "").replace("US", "").replace(" ", "")
    if not t:
        raise OperacionInvalida(f"Falta {campo}.")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"[1-9]\d{0,2}(\.\d{3})+", t):  # 1.000 o 12.500.000: puntos de miles
        t = t.replace(".", "")
    try:
        return Decimal(t)
    except InvalidOperation:
        raise OperacionInvalida(f"{campo.capitalize()} inválido: {txt}") from None


def normalizar_ticker(t: str) -> str:
    t = (t or "").strip().upper()
    if not t or len(t) > 20 or not all(c.isalnum() or c in ".-" for c in t):
        raise OperacionInvalida(f"Ticker inválido: {t or '(vacío)'}")
    return t


# ---------- cálculo de tenencia ----------


@dataclass
class Venta:
    fecha: date
    cantidad: Decimal
    cobrado: Decimal
    costo: Decimal

    @property
    def resultado(self) -> Decimal:
        return self.cobrado - self.costo


@dataclass
class Posicion:
    ticker: str
    moneda: str
    clase: str
    cantidad: Decimal = CERO
    costo: Decimal = CERO  # costo de lo que queda (PPP)
    invertido: Decimal = CERO  # total pagado en compras
    ventas: list[Venta] = field(default_factory=list)
    precio: Decimal | None = None
    precio_fecha: datetime | None = None
    precio_fuente: str = ""

    @property
    def ppp(self) -> Decimal | None:
        return self.costo / self.cantidad * factor(self.clase) if self.cantidad else None

    @property
    def realizado(self) -> Decimal:
        return sum((v.resultado for v in self.ventas), CERO)

    @property
    def valor(self) -> Decimal | None:
        if self.precio is None or not self.cantidad:
            return None
        return self.cantidad * self.precio / factor(self.clase)

    @property
    def no_realizado(self) -> Decimal | None:
        v = self.valor
        return None if v is None else v - self.costo

    @property
    def rendimiento(self) -> Decimal | None:
        nr = self.no_realizado
        return None if nr is None or not self.costo else nr / self.costo * 100


def calcular(ops: list[OperacionInversion]) -> dict[tuple[str, str], Posicion]:
    """Recorre las operaciones en orden y arma la posición de cada (ticker, moneda)."""
    pos: dict[tuple[str, str], Posicion] = {}
    for o in sorted(ops, key=lambda x: (x.fecha, 0 if x.tipo == "compra" else 1, x.id or 0)):
        p = pos.setdefault((o.ticker, o.moneda), Posicion(o.ticker, o.moneda, o.clase))
        p.clase = o.clase
        bruto = Decimal(o.cantidad) * Decimal(o.precio) / factor(o.clase)
        com = Decimal(o.comision or 0)
        if o.tipo == "compra":
            p.cantidad += Decimal(o.cantidad)
            p.costo += bruto + com
            p.invertido += bruto + com
        else:
            cant = Decimal(o.cantidad)
            if cant > p.cantidad:
                raise OperacionInvalida(
                    f"La venta de {o.ticker} del {o.fecha:%d/%m/%Y} supera la tenencia ({p.cantidad.normalize()}).")
            costo = p.costo * cant / p.cantidad
            p.ventas.append(Venta(o.fecha, cant, bruto - com, costo))
            p.cantidad -= cant
            p.costo -= costo
            if not p.cantidad:
                p.costo = CERO
    return pos


def validar_nueva(ops: list[OperacionInversion], nueva: OperacionInversion) -> None:
    calcular([*ops, nueva])


# ---------- precios ----------


def parsear_mercado(datos: list[dict]) -> dict[str, Decimal]:
    precios = {}
    for x in datos:
        try:
            s = str(x["symbol"]).upper()
            v = x.get("c") or x.get("px_bid")
            if v:
                precios[s] = Decimal(str(v))
        except (KeyError, InvalidOperation, TypeError):
            continue
    return precios


def especie_mercado(ticker: str, moneda: str) -> list[str]:
    """Símbolos a buscar: en dólares, primero la especie D (AL30D); después el ticker tal cual."""
    if moneda == "USD" and not ticker.endswith("D"):
        return [ticker + "D", ticker]
    return [ticker]


def actualizar_precios(db: Session, posiciones: list[Posicion], client: httpx.Client | None = None) -> str:
    buscar = [p for p in posiciones if p.cantidad and p.clase != "fci"]
    if not buscar:
        return "No hay tenencias para actualizar."
    propio = client is None
    client = client or httpx.Client(timeout=30)
    mercado: dict[str, Decimal] = {}
    errores = []
    try:
        for panel in PANELES:
            try:
                r = client.get(URL_MERCADO.format(panel=panel))
                r.raise_for_status()
                for k, v in parsear_mercado(r.json()).items():
                    mercado.setdefault(k, v)
            except Exception as e:  # sigue con los otros paneles
                log.warning("No se pudo leer %s: %s", panel, e)
                errores.append(panel)
    finally:
        if propio:
            client.close()
    ahora = datetime.now(UTC).replace(tzinfo=None)
    hechos, faltan = 0, []
    for p in buscar:
        v = next((mercado[s] for s in especie_mercado(p.ticker, p.moneda) if s in mercado), None)
        if v is None:
            faltan.append(p.ticker)
            continue
        fila = db.get(PrecioActivo, (p.ticker, p.moneda)) or PrecioActivo(ticker=p.ticker, moneda=p.moneda)
        fila.precio, fila.fecha, fila.fuente = v, ahora, "data912"
        db.merge(fila)
        hechos += 1
    db.commit()
    msg = f"Precios actualizados: {hechos}."
    if faltan:
        msg += f" Sin cotización (cargalos a mano): {', '.join(sorted(set(faltan)))}."
    if errores:
        msg += f" No respondió: {', '.join(errores)}."
    return msg


# ---------- importación CSV ----------

COLUMNAS = ["fecha", "tipo", "ticker", "clase", "moneda", "cantidad", "precio", "comision"]


def _fecha(t: str) -> date:
    t = t.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    raise OperacionInvalida(f"Fecha inválida: {t}")


def parsear_csv(texto: str, usuario_id: str) -> list[OperacionInversion]:
    """Columnas: fecha;tipo;ticker;clase;moneda;cantidad;precio;comision (separador ; o , o tab).

    La primera fila puede ser el encabezado. clase, moneda y comision son opcionales.
    """
    lineas = [ln for ln in texto.strip().splitlines() if ln.strip()]
    if not lineas:
        return []
    muestra = lineas[0]
    sep = "\t" if "\t" in muestra else (";" if ";" in muestra else ",")
    filas = list(csv.reader(io.StringIO("\n".join(lineas)), delimiter=sep))
    if filas and filas[0] and filas[0][0].strip().lower() == "fecha":
        enc = [c.strip().lower() for c in filas[0]]
        filas = filas[1:]
    else:
        enc = COLUMNAS
    ops = []
    for n, f in enumerate(filas, 1):
        d = {enc[i]: v.strip() for i, v in enumerate(f) if i < len(enc)}
        try:
            tipo = d.get("tipo", "").lower()
            tipo = {"c": "compra", "v": "venta", "buy": "compra", "sell": "venta"}.get(tipo, tipo)
            if tipo not in ("compra", "venta"):
                raise OperacionInvalida(f"Tipo inválido: {d.get('tipo')}")
            clase = (d.get("clase") or "accion").lower()
            if clase not in CLASES:
                raise OperacionInvalida(f"Clase inválida: {clase}")
            moneda = (d.get("moneda") or "ARS").upper().replace("U$S", "USD").replace("$", "ARS")
            if moneda not in MONEDAS:
                raise OperacionInvalida(f"Moneda inválida: {moneda}")
            cantidad = a_decimal(d.get("cantidad"), "cantidad")
            precio = a_decimal(d.get("precio"), "precio")
            comision = a_decimal(d.get("comision") or "0", "comisión")
            if cantidad <= 0 or precio <= 0 or comision < 0:
                raise OperacionInvalida("Cantidad y precio tienen que ser mayores a cero.")
            ops.append(OperacionInversion(
                usuario_id=usuario_id, fecha=_fecha(d.get("fecha", "")), tipo=tipo,
                ticker=normalizar_ticker(d.get("ticker", "")), clase=clase, moneda=moneda,
                cantidad=cantidad, precio=precio, comision=comision, notas="importada"))
        except OperacionInvalida as e:
            raise OperacionInvalida(f"Fila {n}: {e}") from None
    return ops


# ---------- rutas ----------


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy) -> APIRouter:
    router = APIRouter(prefix="/personal/inversiones")

    def mis_ops(db: Session, user: Usuario) -> list[OperacionInversion]:
        return list(db.scalars(select(OperacionInversion).where(OperacionInversion.usuario_id == user.id)
                               .order_by(OperacionInversion.fecha.desc(), OperacionInversion.id.desc())))

    def posiciones(db: Session, ops: list[OperacionInversion]) -> list[Posicion]:
        pos = list(calcular(ops).values())
        for p in pos:
            pr = db.get(PrecioActivo, (p.ticker, p.moneda))
            if pr:
                p.precio, p.precio_fecha, p.precio_fuente = Decimal(pr.precio), pr.fecha, pr.fuente
        return sorted(pos, key=lambda p: (p.moneda, p.ticker))

    def pagina(request: Request, db: Session, user: Usuario, *, error: str | None = None,
               mensaje: str | None = None, csv_texto: str = ""):
        ops = mis_ops(db, user)
        try:
            pos = posiciones(db, ops)
        except OperacionInvalida as e:  # no debería pasar: se valida al cargar
            pos, error = [], str(e)
        abiertas = [p for p in pos if p.cantidad]
        totales = {}
        for m in MONEDAS:
            de_m = [p for p in pos if p.moneda == m]
            if not de_m:
                continue
            ab = [p for p in de_m if p.cantidad]
            con_precio = [p for p in ab if p.valor is not None]
            totales[m] = {
                "costo": sum((p.costo for p in ab), CERO),
                "valor": sum((p.valor for p in con_precio), CERO),
                "no_realizado": sum((p.no_realizado for p in con_precio), CERO),
                "realizado": sum((p.realizado for p in de_m), CERO),
                "sin_precio": len(ab) - len(con_precio),
            }
        mep = cargar_serie(db, "USD_MEP")
        ventas = sorted(((p, v) for p in pos for v in p.ventas), key=lambda x: x[1].fecha, reverse=True)
        return render(request, "personal_inversiones.html", user, ops=ops, abiertas=abiertas, totales=totales,
                      ventas=ventas, clases=CLASES, monedas=MONEDAS, error=error, mensaje=mensaje,
                      csv_texto=csv_texto, mep=mep.valores[-1] if mep.valores else None)

    @router.get("", response_class=HTMLResponse)
    def inicio(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return pagina(request, db, user)

    @router.post("", response_class=HTMLResponse)
    def cargar(request: Request, fecha: str = Form(...), tipo: str = Form(...), ticker: str = Form(...),
               clase: str = Form("accion"), moneda: str = Form("ARS"), cantidad: str = Form(...),
               precio: str = Form(...), comision: str = Form(""), notas: str = Form(""),
               user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        try:
            if tipo not in ("compra", "venta") or clase not in CLASES or moneda not in MONEDAS:
                raise OperacionInvalida("Tipo, clase o moneda inválidos.")
            op = OperacionInversion(
                usuario_id=user.id, fecha=_fecha(fecha), tipo=tipo, ticker=normalizar_ticker(ticker),
                clase=clase, moneda=moneda, cantidad=a_decimal(cantidad, "cantidad"),
                precio=a_decimal(precio, "precio"), comision=a_decimal(comision or "0", "comisión"),
                notas=notas.strip()[:200])
            if op.cantidad <= 0 or op.precio <= 0 or op.comision < 0:
                raise OperacionInvalida("Cantidad y precio tienen que ser mayores a cero.")
            if op.fecha > hoy():
                raise OperacionInvalida("La fecha no puede ser futura.")
            validar_nueva(mis_ops(db, user), op)
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e))
        db.add(op)
        db.commit()
        return redirigir(request, "/personal/inversiones")

    @router.post("/importar", response_class=HTMLResponse)
    def importar(request: Request, texto: str = Form(...), user: Usuario = Depends(get_user),
                 db: Session = Depends(get_db)):
        try:
            nuevas = parsear_csv(texto, user.id)
            if not nuevas:
                raise OperacionInvalida("No había filas para importar.")
            calcular([*mis_ops(db, user), *nuevas])
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e), csv_texto=texto)
        db.add_all(nuevas)
        db.commit()
        return pagina(request, db, user, mensaje=f"Importadas {len(nuevas)} operaciones.")

    @router.post("/{oid}/borrar", response_class=HTMLResponse)
    def borrar(request: Request, oid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        op = db.get(OperacionInversion, oid)
        if op is None or op.usuario_id != user.id:
            raise HTTPException(404, "No existe o no la podés ver.")
        resto = [o for o in mis_ops(db, user) if o.id != oid]
        try:
            calcular(resto)
        except OperacionInvalida:
            return pagina(request, db, user, error="No se puede borrar esa compra: quedaría una venta sin tenencia. "
                                                   "Borrá antes la venta.")
        db.delete(op)
        db.commit()
        return redirigir(request, "/personal/inversiones")

    @router.post("/precios", response_class=HTMLResponse)
    def precios(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        msg = actualizar_precios(db, posiciones(db, mis_ops(db, user)))
        return pagina(request, db, user, mensaje=msg)

    @router.post("/precio", response_class=HTMLResponse)
    def precio_manual(request: Request, ticker: str = Form(...), moneda: str = Form(...), precio: str = Form(...),
                      user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        try:
            t = normalizar_ticker(ticker)
            v = a_decimal(precio, "precio")
            if moneda not in MONEDAS or v <= 0:
                raise OperacionInvalida("Precio o moneda inválidos.")
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e))
        db.merge(PrecioActivo(ticker=t, moneda=moneda, precio=v,
                              fecha=datetime.now(UTC).replace(tzinfo=None), fuente="manual"))
        db.commit()
        return redirigir(request, "/personal/inversiones")

    return router
