"""Cotizaciones históricas del dólar (oficial, MEP y blue), guardadas en indice_valor.

Fuente: ArgentinaDatos (https://api.argentinadatos.com/v1/cotizaciones/dolares/{casa}), pública y sin
clave. Devuelve una lista de {"casa", "compra", "venta", "fecha"}. Se guarda el valor de venta.
Casas: "oficial", "bolsa" (MEP) y "blue".
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import IndiceValor

log = logging.getLogger(__name__)

URL = "https://api.argentinadatos.com/v1/cotizaciones/dolares/{casa}"
CASAS = {"USD_OFICIAL": "oficial", "USD_MEP": "bolsa", "USD_BLUE": "blue"}
NOMBRES = {"USD_OFICIAL": "Oficial", "USD_MEP": "MEP", "USD_BLUE": "Blue"}
DESDE = date(2018, 10, 1)  # el MEP de ArgentinaDatos arranca a fines de 2018


def parsear(datos: list[dict], desde: date) -> list[tuple[date, Decimal]]:
    pares = []
    for x in datos:
        try:
            f = date.fromisoformat(str(x["fecha"])[:10])
            v = x.get("venta") if x.get("venta") is not None else x.get("compra")
            if f >= desde and v is not None:
                pares.append((f, Decimal(str(v))))
        except (KeyError, ValueError):
            continue
    return pares


def actualizar_dolar(session: Session, client: httpx.Client | None = None) -> dict[str, str]:
    res: dict[str, str] = {}
    propio = client is None
    client = client or httpx.Client(timeout=30)
    try:
        for indice, casa in CASAS.items():
            try:
                primera, ultima = session.execute(
                    select(func.min(IndiceValor.fecha), func.max(IndiceValor.fecha)).where(IndiceValor.indice == indice)
                ).one()
                # Si falta historia vieja (instalaciones que bajaban desde 2024), se completa todo
                completo = primera is None or primera > DESDE + timedelta(days=60)
                desde = DESDE if completo else ultima - timedelta(days=7)
                r = client.get(URL.format(casa=casa))
                r.raise_for_status()
                nuevos = 0
                for f, v in parsear(r.json(), desde):
                    fila = session.get(IndiceValor, (indice, f))
                    if fila is None:
                        session.add(IndiceValor(indice=indice, fecha=f, valor=v))
                        nuevos += 1
                    elif fila.valor != v:
                        fila.valor = v
                session.commit()
                res[indice] = f"{nuevos} valores nuevos"
            except Exception as e:  # no frena el resto
                session.rollback()
                log.warning("No se pudo actualizar %s: %s", indice, e)
                res[indice] = f"error: {e}"
    finally:
        if propio:
            client.close()
    return res
