"""Pruebas de Inversiones. Todos los datos son inventados."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from gestion_hogar import inversiones as inv
from gestion_hogar.config import Settings
from gestion_hogar.main import crear_app
from gestion_hogar.models import OperacionInversion, PrecioActivo, make_session_factory

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/ing"}
BETO = {"X-Remote-User-Id": "u-beto", "X-Remote-User-Display-Name": "Beto", "X-Ingress-Path": "/ing"}


def op(tipo, cant, precio, com="0", f=date(2026, 1, 10), ticker="QQQX", clase="accion", moneda="ARS", i=None):
    return OperacionInversion(id=i, usuario_id="u", fecha=f, tipo=tipo, ticker=ticker, clase=clase, moneda=moneda,
                              cantidad=Decimal(cant), precio=Decimal(precio), comision=Decimal(com))


def test_ppp_y_resultado_realizado():
    pos = inv.calcular([
        op("compra", 10, 100, "10", date(2026, 1, 1)),
        op("compra", 10, 200, "10", date(2026, 2, 1)),
        op("venta", 5, 300, "5", date(2026, 3, 1)),
    ])
    p = pos[("QQQX", "ARS")]
    # costo total 3020 por 20 → 151 cada una
    assert p.cantidad == 15
    assert p.costo == Decimal("2265")
    assert p.ppp == Decimal("151")
    v = p.ventas[0]
    assert v.cobrado == Decimal("1495") and v.costo == Decimal("755")
    assert p.realizado == Decimal("740")
    p.precio = Decimal(160)
    assert p.valor == Decimal(2400)
    assert p.no_realizado == Decimal(135)


def test_bono_cotiza_cada_100():
    p = inv.calcular([op("compra", 1000, 60, clase="bono", ticker="BON1", moneda="USD")])[("BON1", "USD")]
    assert p.costo == Decimal(600)
    assert p.ppp == Decimal(60)
    p.precio = Decimal(66)
    assert p.no_realizado == Decimal(60)


def test_no_vende_mas_de_lo_que_tiene():
    with pytest.raises(inv.OperacionInvalida):
        inv.calcular([op("compra", 5, 10, f=date(2026, 2, 1)), op("venta", 5, 10, f=date(2026, 1, 1))])
    with pytest.raises(inv.OperacionInvalida):
        inv.calcular([op("compra", 5, 10), op("venta", 6, 10)])


def test_venta_total_deja_costo_cero():
    p = inv.calcular([op("compra", 3, 10), op("compra", 3, 11), op("venta", 6, 12)])[("QQQX", "ARS")]
    assert p.cantidad == 0 and p.costo == 0 and p.valor is None


def test_csv():
    ops = inv.parsear_csv(
        "fecha;tipo;ticker;clase;moneda;cantidad;precio;comision\n"
        "10/03/2026;compra;aaa;cedear;USD;100;12,5;1\n"
        "2026-04-01;v;AAA;cedear;USD;40;13;\n", "u")
    assert [o.tipo for o in ops] == ["compra", "venta"]
    assert ops[0].ticker == "AAA" and ops[0].precio == Decimal("12.5") and ops[0].fecha == date(2026, 3, 10)
    assert ops[1].comision == 0
    sin_encabezado = inv.parsear_csv("2026-01-02,compra,BBB,accion,ARS,1,1.000", "u")
    assert sin_encabezado[0].precio == Decimal(1000)
    assert inv.a_decimal("0.625") == Decimal("0.625") and inv.a_decimal("12.5") == Decimal("12.5")
    with pytest.raises(inv.OperacionInvalida, match="Fila 1"):
        inv.parsear_csv("2026-01-02;regalo;BBB;accion;ARS;1;1", "u")


def test_parsear_mercado_y_especie():
    assert inv.parsear_mercado([{"symbol": "aaa", "c": 10.5}, {"symbol": "X"}, {"c": 1}]) == {"AAA": Decimal("10.5")}
    assert inv.especie_mercado("AL30", "USD") == ["AL30D", "AL30"]
    assert inv.especie_mercado("AL30", "ARS") == ["AL30"]


@pytest.fixture
def entorno(tmp_path):
    s = Settings(data_dir=tmp_path)
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    return s, TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)


def cargar(client, **kw):
    datos = {"fecha": "2026-01-10", "tipo": "compra", "ticker": "QQQX", "clase": "accion", "moneda": "ARS",
             "cantidad": "10", "precio": "1.000,50", "comision": "100"} | kw
    return client.post("/personal/inversiones", data=datos, headers=ANA)


def test_flujo_web_y_privacidad(entorno):
    s, client = entorno
    assert client.get("/personal/inversiones", headers=ANA).status_code == 200
    assert cargar(client).status_code == 303
    assert cargar(client, tipo="venta", cantidad="4", precio="1.200", fecha="2026-02-01").status_code == 303
    r = cargar(client, tipo="venta", cantidad="100", fecha="2026-02-02")
    assert r.status_code == 200 and "supera la tenencia" in r.text
    r = client.post("/personal/inversiones/precio", data={"ticker": "QQQX", "moneda": "ARS", "precio": "1500"},
                    headers=ANA)
    assert r.status_code == 303
    pagina = client.get("/personal/inversiones", headers=ANA).text
    assert "Tenencia" in pagina and "QQQX" in pagina and "Ventas y resultado realizado" in pagina
    # Beto no ve nada de Ana ni puede borrar sus operaciones
    assert "QQQX" not in client.get("/personal/inversiones", headers=BETO).text
    db = make_session_factory(f"sqlite:///{s.db_path}")()
    ids = [o.id for o in db.query(OperacionInversion).order_by(OperacionInversion.fecha)]
    assert client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=BETO).status_code == 404
    # No se puede borrar la compra mientras exista la venta
    r = client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=ANA)
    assert "Borrá antes la venta" in r.text
    assert client.post(f"/personal/inversiones/{ids[1]}/borrar", headers=ANA).status_code == 303
    assert client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=ANA).status_code == 303


def test_importar_web(entorno):
    _, client = entorno
    r = client.post("/personal/inversiones/importar", headers=ANA,
                    data={"texto": "2026-01-02;compra;BBB;accion;ARS;5;100;0\n2026-01-03;venta;BBB;accion;ARS;9;100;0"})
    assert "supera la tenencia" in r.text
    r = client.post("/personal/inversiones/importar", headers=ANA,
                    data={"texto": "2026-01-02;compra;BBB;accion;ARS;5;100;0\n2026-01-03;venta;BBB;accion;ARS;2;120;0"})
    assert "Importadas 2 operaciones" in r.text


def test_actualizar_precios(entorno):
    s, _ = entorno
    db = make_session_factory(f"sqlite:///{s.db_path}")()
    pos = list(inv.calcular([op("compra", 1, 1, ticker="AL30", clase="bono", moneda="USD"),
                             op("compra", 1, 1, ticker="ZZZ"),
                             op("compra", 1, 1, ticker="FONDO", clase="fci")]).values())

    def responder(req: httpx.Request):
        if req.url.path.endswith("arg_bonds"):
            return httpx.Response(200, json=[{"symbol": "AL30", "c": 90000}, {"symbol": "AL30D", "c": 62.5}])
        if req.url.path.endswith("arg_cedears"):
            return httpx.Response(500)
        return httpx.Response(200, json=[])

    msg = inv.actualizar_precios(db, pos, httpx.Client(transport=httpx.MockTransport(responder)))
    assert "actualizados: 1" in msg and "ZZZ" in msg and "arg_cedears" in msg and "FONDO" not in msg
    assert db.get(PrecioActivo, ("AL30", "USD")).precio == Decimal("62.5")
