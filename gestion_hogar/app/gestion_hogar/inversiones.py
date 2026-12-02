"""Inversiones: registro de compras, ventas y ajustes; tenencia y resultado en pesos y en dólares MEP.

Cada activo se identifica por el ticker de su especie en pesos (GGAL, AAPL, AL30). La moneda de la operación
es con qué se pagó o cobró: se puede comprar en dólares (especie D) y vender en pesos, y es el mismo activo.

Cada operación se valoriza en las dos monedas con el MEP de su día (el que trae la operación o, si no, la serie
USD_MEP). El costo se lleva por precio promedio ponderado (PPP) en cada moneda: la comisión de la compra suma al
costo y la de la venta resta a lo cobrado. Un ajuste suma o resta cantidad sin plata (split, dividendo en
acciones, canje): el costo total no cambia. Dividendos y rentas en efectivo se suman aparte como cobrado; una
amortización devuelve capital y baja el costo (si ya no hay tenencia, cuenta como cobrado).
Los bonos y ON cotizan cada 100 nominales.

Precios de mercado: data912 (https://data912.com/live/arg_stocks, arg_cedears, arg_bonds), público y sin
clave. Cada endpoint devuelve una lista de {"symbol", "c" (último), "px_bid", "px_ask", …}.
La app no opera: no manda órdenes a ningún broker.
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
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .indices import Serie, cargar_serie
from .models import OperacionInversion, PrecioActivo, Usuario

log = logging.getLogger(__name__)

CLASES = {"accion": "Acción", "cedear": "CEDEAR", "bono": "Bono / ON", "fci": "FCI", "otro": "Otro"}
TIPOS = {"compra": "Compra", "venta": "Venta", "ajuste": "Ajuste", "dividendo": "Dividendo", "renta": "Renta",
         "amortizacion": "Amortización"}
COBROS = {"dividendo", "renta", "amortizacion"}  # el monto cobrado va en "precio"; negativo = cargo o retención
MONEDAS = ["ARS", "USD"]
URL_MERCADO = "https://data912.com/live/{panel}"
PANELES = ["arg_stocks", "arg_cedears", "arg_bonds"]
CERO = Decimal(0)
MAX_CSV = 2 * 1024 * 1024
TOLERANCIA_MEP = 10  # días hacia atrás para buscar el MEP de una fecha sin cotización (feriados)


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
    elif re.fullmatch(r"-?[1-9]\d{0,2}(\.\d{3}){2,}", t):  # 12.500.000: puntos de miles
        t = t.replace(".", "")
    # Un solo punto es decimal (1.615 = uno coma seiscientos quince, típico de precios en dólares)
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
class Montos:
    """Un importe en pesos y en dólares MEP. None si falta el tipo de cambio para convertir."""

    ars: Decimal | None = CERO
    usd: Decimal | None = CERO

    def __add__(self, o: Montos) -> Montos:
        return Montos(_suma(self.ars, o.ars), _suma(self.usd, o.usd))

    def __sub__(self, o: Montos) -> Montos:
        return self + o * Decimal(-1)

    def __mul__(self, k: Decimal) -> Montos:
        return Montos(None if self.ars is None else self.ars * k, None if self.usd is None else self.usd * k)

    def en(self, moneda: str) -> Decimal | None:
        return self.ars if moneda == "ARS" else self.usd


def _suma(a, b):
    return None if a is None or b is None else a + b


def convertir(monto: Decimal, moneda: str, tc: Decimal | None) -> Montos:
    if moneda == "ARS":
        return Montos(monto, monto / tc if tc else None)
    return Montos(monto * tc if tc else None, monto)


@dataclass
class Venta:
    fecha: date
    cantidad: Decimal
    moneda: str
    cobrado: Montos
    costo: Montos

    @property
    def resultado(self) -> Montos:
        return self.cobrado - self.costo


@dataclass
class Posicion:
    ticker: str
    clase: str
    cantidad: Decimal = CERO
    costo: Montos = field(default_factory=Montos)  # costo de lo que queda (PPP)
    ventas: list[Venta] = field(default_factory=list)
    monedas: set[str] = field(default_factory=set)
    sin_tc: bool = False  # alguna operación sin MEP: lo convertido queda incompleto
    cobrado: Montos = field(default_factory=Montos)  # dividendos y rentas en efectivo
    amortizado: Montos = field(default_factory=Montos)  # capital devuelto por amortizaciones
    precio: Decimal | None = None
    precio_moneda: str = "ARS"
    precio_fecha: datetime | None = None
    precio_fuente: str = ""
    mep: Decimal | None = None  # MEP actual, para pasar el valor a la otra moneda
    # Costo en pesos de hoy (cada compra llevada por IPC hasta hoy). None si falta el IPC o el MEP de alguna.
    costo_real: Decimal | None = CERO

    def ppp(self, moneda: str) -> Decimal | None:
        c = self.costo.en(moneda)
        return None if c is None or not self.cantidad else c / self.cantidad * factor(self.clase)

    @property
    def realizado(self) -> Montos:
        total = Montos()
        for v in self.ventas:
            total = total + v.resultado
        return total

    @property
    def total(self) -> Montos:
        """Resultado total: no realizado + realizado + cobrado."""
        t = self.realizado + self.cobrado
        return t + self.no_realizado if self.no_realizado is not None else t

    @property
    def valor(self) -> Montos | None:
        if self.precio is None or not self.cantidad:
            return None
        return convertir(self.cantidad * self.precio / factor(self.clase), self.precio_moneda, self.mep)

    @property
    def no_realizado(self) -> Montos | None:
        v = self.valor
        return None if v is None else v - self.costo

    def rendimiento_real(self) -> Decimal | None:
        """% contra la inflación: valor de hoy en pesos contra lo invertido llevado a pesos de hoy por IPC."""
        v = self.valor
        if v is None or v.ars is None or not self.costo_real:
            return None
        return (v.ars / self.costo_real - 1) * 100

    def rendimiento(self, moneda: str) -> Decimal | None:
        nr, c = self.no_realizado, self.costo.en(moneda)
        if nr is None or nr.en(moneda) is None or not c:
            return None
        return nr.en(moneda) / c * 100


def orden(o: OperacionInversion):
    return (o.fecha, {"ajuste": 0, "compra": 1, "venta": 2}.get(o.tipo, 3), o.id or 0)


def cobros_por_anio(ops: list[OperacionInversion], mep: Serie | None = None) -> list[tuple[int, Montos, Montos]]:
    """(año, dividendos + rentas, amortizaciones) con el MEP de cada cobro."""
    anios: dict[int, list[Montos]] = {}
    for o in ops:
        if o.tipo not in COBROS:
            continue
        tc = tipo_cambio(o, mep)
        fila = anios.setdefault(o.fecha.year, [Montos(), Montos()])
        i = 1 if o.tipo == "amortizacion" else 0
        fila[i] = fila[i] + convertir(Decimal(o.precio), o.moneda, tc)
    return [(a, v[0], v[1]) for a, v in sorted(anios.items(), reverse=True)]


def tipo_cambio(o: OperacionInversion, mep: Serie | None) -> Decimal | None:
    if o.tipo_cambio:
        return Decimal(o.tipo_cambio)
    return mep.exacto_o_anterior(o.fecha, TOLERANCIA_MEP) if mep and mep.valores else None


def ajuste_ipc(ipc: Serie | None, hoy: date | None):
    """Función fecha → factor para llevar pesos de esa fecha a pesos de hoy (None si no hay IPC)."""
    if not ipc or not ipc.valores:
        return lambda _f: None
    ref, _ = ipc.valor(hoy or date.today())

    def k(f: date) -> Decimal | None:
        base, _ = ipc.valor(f)
        return ref / base if ref and base else None

    return k


def calcular(ops: list[OperacionInversion], mep: Serie | None = None, ipc: Serie | None = None,
             hoy: date | None = None) -> dict[str, Posicion]:
    """Recorre las operaciones en orden y arma la posición de cada ticker."""
    pos: dict[str, Posicion] = {}
    k_ipc = ajuste_ipc(ipc, hoy)

    def real(m: Montos, f: date) -> Decimal | None:
        k = k_ipc(f)
        return None if k is None or m.ars is None else m.ars * k
    for o in sorted(ops, key=orden):
        p = pos.setdefault(o.ticker, Posicion(o.ticker, o.clase))
        p.clase = o.clase
        cant = Decimal(o.cantidad)
        if o.tipo == "ajuste":
            if cant < 0 and -cant > p.cantidad:
                raise OperacionInvalida(f"El ajuste de {o.ticker} del {o.fecha:%d/%m/%Y} deja la tenencia negativa.")
            if cant < 0:
                p.costo = p.costo * ((p.cantidad + cant) / p.cantidad)
                if p.costo_real is not None:
                    p.costo_real = p.costo_real * ((p.cantidad + cant) / p.cantidad)
            p.cantidad += cant
            if not p.cantidad:
                p.costo = Montos()
                p.costo_real = CERO
            continue
        tc = tipo_cambio(o, mep)
        if tc is None:
            p.sin_tc = True
        if o.tipo in COBROS:
            m = convertir(Decimal(o.precio), o.moneda, tc)
            if o.tipo == "amortizacion" and p.cantidad:
                p.costo = p.costo - m
                p.amortizado = p.amortizado + m
                r = real(m, o.fecha)
                p.costo_real = None if r is None or p.costo_real is None else p.costo_real - r
            else:
                p.cobrado = p.cobrado + m
            continue
        p.monedas.add(o.moneda)
        bruto = cant * Decimal(o.precio) / factor(o.clase)
        com = Decimal(o.comision or 0)
        if o.tipo == "compra":
            p.cantidad += cant
            m = convertir(bruto + com, o.moneda, tc)
            p.costo = p.costo + m
            r = real(m, o.fecha)
            p.costo_real = None if r is None or p.costo_real is None else p.costo_real + r
        else:
            if cant > p.cantidad:
                raise OperacionInvalida(
                    f"La venta de {o.ticker} del {o.fecha:%d/%m/%Y} supera la tenencia ({p.cantidad.normalize()}).")
            costo = p.costo * (cant / p.cantidad)
            if p.costo_real is not None:
                p.costo_real = p.costo_real * (1 - cant / p.cantidad)
            p.ventas.append(Venta(o.fecha, cant, o.moneda, convertir(bruto - com, o.moneda, tc), costo))
            p.cantidad -= cant
            p.costo = p.costo - costo
            if not p.cantidad:
                p.costo = Montos()
                p.costo_real = CERO
    return pos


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
        v = mercado.get(p.ticker)
        if v is None:
            faltan.append(p.ticker)
            continue
        db.merge(PrecioActivo(ticker=p.ticker, moneda="ARS", precio=v, fecha=ahora, fuente="data912"))
        hechos += 1
    db.commit()
    msg = f"Precios actualizados: {hechos}."
    if faltan:
        msg += f" Sin cotización (cargalos a mano): {', '.join(sorted(set(faltan)))}."
    if errores:
        msg += f" No respondió: {', '.join(errores)}."
    return msg


# ---------- importación CSV ----------

COLUMNAS = ["fecha", "tipo", "ticker", "clase", "moneda", "cantidad", "precio", "comision", "tipo_cambio",
            "id_origen", "notas"]


def _fecha(t: str) -> date:
    t = (t or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    raise OperacionInvalida(f"Fecha inválida: {t or '(vacía)'}")


def armar_operacion(d: dict, usuario_id: str) -> OperacionInversion:
    tipo = (d.get("tipo") or "").strip().lower()
    tipo = {"c": "compra", "v": "venta", "a": "ajuste", "buy": "compra", "sell": "venta",
                                     "amortización": "amortizacion", "dividendos": "dividendo", "rentas": "renta"}.get(tipo, tipo)
    if tipo not in TIPOS:
        raise OperacionInvalida(f"Tipo inválido: {d.get('tipo')}")
    clase = (d.get("clase") or "accion").strip().lower()
    if clase not in CLASES:
        raise OperacionInvalida(f"Clase inválida: {clase}")
    moneda = (d.get("moneda") or "ARS").strip().upper().replace("U$S", "USD").replace("US$", "USD")
    moneda = "ARS" if moneda in ("$", "AR$", "") else moneda
    if moneda not in MONEDAS:
        raise OperacionInvalida(f"Moneda inválida: {moneda}")
    cantidad = a_decimal(d.get("cantidad") or ("0" if tipo in COBROS else ""), "cantidad")
    precio = a_decimal(d.get("precio") or "0", "precio")
    comision = a_decimal(d.get("comision") or "0", "comisión")
    tc = a_decimal(d["tipo_cambio"], "tipo de cambio") if (d.get("tipo_cambio") or "").strip() else None
    if tipo == "ajuste":
        if not cantidad:
            raise OperacionInvalida("El ajuste tiene que tener cantidad.")
        precio, comision = CERO, CERO
    elif tipo in COBROS:
        if not precio:
            raise OperacionInvalida("Falta el monto cobrado (va en precio).")
        comision = CERO
    elif cantidad <= 0 or precio <= 0 or comision < 0:
        raise OperacionInvalida("Cantidad y precio tienen que ser mayores a cero.")
    if tc is not None and tc <= 0:
        raise OperacionInvalida("El tipo de cambio tiene que ser mayor a cero.")
    origen = (d.get("id_origen") or "").strip()[:40] or None
    return OperacionInversion(
        usuario_id=usuario_id, fecha=_fecha(d.get("fecha", "")), tipo=tipo,
        ticker=normalizar_ticker(d.get("ticker", "")), clase=clase, moneda=moneda, cantidad=cantidad,
        precio=precio, comision=comision, tipo_cambio=tc, id_origen=origen,
        notas=(d.get("notas") or "").strip()[:200])


def parsear_csv(texto: str, usuario_id: str) -> list[OperacionInversion]:
    """Columnas: fecha;tipo;ticker;clase;moneda;cantidad;precio;comision;tipo_cambio;id_origen;notas.

    Separador ; , o tabulación. La primera fila puede ser el encabezado (entonces el orden es libre). Desde
    clase en adelante son opcionales.
    """
    lineas = [ln for ln in texto.lstrip("﻿").strip().splitlines() if ln.strip()]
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
        d = {enc[i]: v for i, v in enumerate(f) if i < len(enc)}
        try:
            ops.append(armar_operacion(d, usuario_id))
        except OperacionInvalida as e:
            raise OperacionInvalida(f"Fila {n}: {e}") from None
    return ops


# ---------- rutas ----------


def crear_router(*, settings, get_user, get_db, render, redirigir, hoy) -> APIRouter:
    router = APIRouter(prefix="/personal/inversiones")

    def mis_ops(db: Session, user: Usuario) -> list[OperacionInversion]:
        return list(db.scalars(select(OperacionInversion).where(OperacionInversion.usuario_id == user.id)
                               .order_by(OperacionInversion.fecha.desc(), OperacionInversion.id.desc())))

    def posiciones(db: Session, ops: list[OperacionInversion], mep: Serie) -> list[Posicion]:
        actual = mep.valores[-1] if mep.valores else None
        pos = list(calcular(ops, mep, cargar_serie(db, "IPC"), hoy()).values())
        for p in pos:
            p.mep = actual
            pr = db.get(PrecioActivo, (p.ticker, "ARS")) or db.get(PrecioActivo, (p.ticker, "USD"))
            if pr:
                p.precio, p.precio_moneda = Decimal(pr.precio), pr.moneda
                p.precio_fecha, p.precio_fuente = pr.fecha, pr.fuente
        return sorted(pos, key=lambda p: p.ticker)

    def pagina(request: Request, db: Session, user: Usuario, *, error: str | None = None,
               mensaje: str | None = None, csv_texto: str = ""):
        ops = mis_ops(db, user)
        mep = cargar_serie(db, "USD_MEP")
        try:
            pos = posiciones(db, ops, mep)
        except OperacionInvalida as e:  # no debería pasar: se valida al cargar
            pos, error = [], str(e)
        abiertas = [p for p in pos if p.cantidad]
        con_valor = [p for p in abiertas if p.valor is not None]
        tot = {"costo": Montos(), "valor": Montos(), "no_realizado": Montos(), "realizado": Montos(),
               "cobrado": Montos()}
        for p in abiertas:
            tot["costo"] = tot["costo"] + p.costo
        valor_real = costo_real = CERO
        for p in con_valor:
            tot["valor"] = tot["valor"] + p.valor
            tot["no_realizado"] = tot["no_realizado"] + p.no_realizado
            if p.costo_real and p.valor.ars is not None:
                valor_real += p.valor.ars
                costo_real += p.costo_real
        rend = {"real": (valor_real / costo_real - 1) * 100 if costo_real else None,
                "usd": None, "ars": None}
        if tot["costo"].usd and tot["no_realizado"].usd is not None and con_valor:
            costo_usd = sum((p.costo.usd for p in con_valor if p.costo.usd is not None), CERO)
            rend["usd"] = tot["no_realizado"].usd / costo_usd * 100 if costo_usd else None
        if con_valor and tot["no_realizado"].ars is not None:
            costo_ars = sum((p.costo.ars for p in con_valor if p.costo.ars is not None), CERO)
            rend["ars"] = tot["no_realizado"].ars / costo_ars * 100 if costo_ars else None
        for p in pos:
            tot["realizado"] = tot["realizado"] + p.realizado
            tot["cobrado"] = tot["cobrado"] + p.cobrado
        tot["total"] = tot["no_realizado"] + tot["realizado"] + tot["cobrado"]
        ventas = sorted(((p, v) for p in pos for v in p.ventas), key=lambda x: x[1].fecha, reverse=True)
        cerradas = [p for p in pos if not p.cantidad and p.ventas]
        return render(request, "personal_inversiones.html", user, ops=ops, abiertas=abiertas, tot=tot, rend=rend,
                      sin_precio=len(abiertas) - len(con_valor), sin_tc=any(p.sin_tc for p in pos),
                      ventas=ventas, cerradas=cerradas, cobros=cobros_por_anio(ops, mep), clases=CLASES, tipos=TIPOS, monedas=MONEDAS,
                      error=error, mensaje=mensaje, csv_texto=csv_texto,
                      mep=mep.valores[-1] if mep.valores else None, mep_fecha=mep.ultima_fecha)

    @router.get("", response_class=HTMLResponse)
    def inicio(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        return pagina(request, db, user)

    @router.post("", response_class=HTMLResponse)
    async def cargar(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        form = await request.form()
        d = {k: str(form.get(k) or "") for k in COLUMNAS}
        d["id_origen"] = ""
        try:
            op = armar_operacion(d, user.id)
            if op.fecha > hoy():
                raise OperacionInvalida("La fecha no puede ser futura.")
            calcular([*mis_ops(db, user), op])
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e))
        db.add(op)
        db.commit()
        return redirigir(request, "/personal/inversiones")

    @router.post("/importar", response_class=HTMLResponse)
    def importar(request: Request, texto: str = Form(""), archivo: UploadFile | None = File(None),
                 user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        if archivo is not None and archivo.filename:
            datos = archivo.file.read(MAX_CSV + 1)
            if len(datos) > MAX_CSV:
                return pagina(request, db, user, error="El archivo es muy grande (máximo 2 MB).")
            texto = datos.decode("utf-8", errors="replace")
        try:
            nuevas = parsear_csv(texto, user.id)
            if not nuevas:
                raise OperacionInvalida("No había filas para importar.")
            existentes = mis_ops(db, user)
            ya = {o.id_origen for o in existentes if o.id_origen}
            vistos: set[str] = set()
            agregar = []
            for o in nuevas:
                if o.id_origen and (o.id_origen in ya or o.id_origen in vistos):
                    continue
                if o.id_origen:
                    vistos.add(o.id_origen)
                agregar.append(o)
            calcular([*existentes, *agregar])
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e), csv_texto=texto if len(texto) < 20000 else "")
        db.add_all(agregar)
        db.commit()
        repetidas = len(nuevas) - len(agregar)
        msg = f"Importadas {len(agregar)} operaciones."
        if repetidas:
            msg += f" {repetidas} ya estaban y no se duplicaron."
        return pagina(request, db, user, mensaje=msg)

    @router.post("/{oid}/borrar", response_class=HTMLResponse)
    def borrar(request: Request, oid: int, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        op = db.get(OperacionInversion, oid)
        if op is None or op.usuario_id != user.id:
            raise HTTPException(404, "No existe o no la podés ver.")
        try:
            calcular([o for o in mis_ops(db, user) if o.id != oid])
        except OperacionInvalida:
            return pagina(request, db, user, error="No se puede borrar esa operación: quedaría una venta sin "
                                                   "tenencia. Borrá antes la venta.")
        db.delete(op)
        db.commit()
        return redirigir(request, "/personal/inversiones")

    @router.post("/precios", response_class=HTMLResponse)
    def precios(request: Request, user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        msg = actualizar_precios(db, posiciones(db, mis_ops(db, user), cargar_serie(db, "USD_MEP")))
        return pagina(request, db, user, mensaje=msg)

    @router.post("/precio", response_class=HTMLResponse)
    def precio_manual(request: Request, ticker: str = Form(...), moneda: str = Form("ARS"),
                      precio: str = Form(...), user: Usuario = Depends(get_user), db: Session = Depends(get_db)):
        try:
            t = normalizar_ticker(ticker)
            v = a_decimal(precio, "precio")
            if moneda not in MONEDAS or v <= 0:
                raise OperacionInvalida("Precio o moneda inválidos.")
        except OperacionInvalida as e:
            return pagina(request, db, user, error=str(e))
        # Un solo precio por activo: el manual reemplaza al de la otra moneda
        otra = db.get(PrecioActivo, (t, "USD" if moneda == "ARS" else "ARS"))
        if otra:
            db.delete(otra)
        db.merge(PrecioActivo(ticker=t, moneda=moneda, precio=v,
                              fecha=datetime.now(UTC).replace(tzinfo=None), fuente="manual"))
        db.commit()
        return redirigir(request, "/personal/inversiones")

    return router
