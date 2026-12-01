"""Pruebas de Inversiones. Todos los datos son inventados."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from gestion_hogar import inversiones as inv
from gestion_hogar.config import Settings
from gestion_hogar.indices import Serie
from gestion_hogar.main import crear_app
from gestion_hogar.models import IndiceValor, OperacionInversion, PrecioActivo, make_session_factory

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/ing"}
BETO = {"X-Remote-User-Id": "u-beto", "X-Remote-User-Display-Name": "Beto", "X-Ingress-Path": "/ing"}


def op(tipo, cant, precio, com="0", f=date(2026, 1, 10), ticker="QQQX", clase="accion", moneda="ARS", tc=None):
    return OperacionInversion(usuario_id="u", fecha=f, tipo=tipo, ticker=ticker, clase=clase, moneda=moneda,
                              cantidad=Decimal(cant), precio=Decimal(precio), comision=Decimal(com),
                              tipo_cambio=Decimal(tc) if tc else None)


def test_ppp_y_resultado_realizado_en_dos_monedas():
    pos = inv.calcular([
        op("compra", 10, 100, "10", date(2026, 1, 1), tc=10),
        op("compra", 10, 200, "10", date(2026, 2, 1), tc=20),
        op("venta", 5, 300, "5", date(2026, 3, 1), tc=30),
    ])
    p = pos["QQQX"]
    # costo ARS 3020 por 20 → 151; costo USD 101 + 100,5 = 201,5
    assert p.cantidad == 15
    assert p.costo.ars == Decimal("2265")
    assert p.ppp("ARS") == Decimal("151")
    assert p.costo.usd == Decimal("151.125")
    v = p.ventas[0]
    assert v.cobrado.ars == Decimal("1495") and v.costo.ars == Decimal("755")
    assert p.realizado.ars == Decimal("740")
    assert v.cobrado.usd.quantize(Decimal("0.01")) == Decimal("49.83")
    assert (p.realizado.usd).quantize(Decimal("0.01")) == Decimal("-0.54")  # en dólares, casi empate
    p.precio, p.mep = Decimal(160), Decimal(40)
    assert p.valor.ars == Decimal(2400) and p.valor.usd == Decimal(60)
    assert p.no_realizado.ars == Decimal(135)


def test_compra_en_dolares_y_venta_en_pesos_es_el_mismo_activo():
    p = inv.calcular([
        op("compra", 10, 5, moneda="USD", f=date(2026, 1, 5), tc=1000),
        op("venta", 10, 6000, moneda="ARS", f=date(2026, 2, 5), tc=1100),
    ])["QQQX"]
    assert p.cantidad == 0
    assert p.realizado.usd.quantize(Decimal("0.01")) == Decimal("4.55")
    assert p.realizado.ars == Decimal(10000)
    assert p.monedas == {"ARS", "USD"}


def test_mep_de_la_serie_y_faltante():
    serie = Serie.desde_pares("USD_MEP", [(date(2026, 1, 2), Decimal(1000))])
    p = inv.calcular([op("compra", 2, 500, f=date(2026, 1, 5))], serie)["QQQX"]
    assert p.costo.usd == Decimal(1) and not p.sin_tc
    p = inv.calcular([op("compra", 2, 500, f=date(2025, 1, 5))], serie)["QQQX"]
    assert p.costo.usd is None and p.sin_tc and p.costo.ars == Decimal(1000)


def test_ajuste_por_split_mantiene_el_costo():
    p = inv.calcular([op("compra", 10, 300, tc=10), op("ajuste", 20, 0, f=date(2026, 2, 1)),
                      op("venta", 15, 100, f=date(2026, 3, 1), tc=10)])["QQQX"]
    assert p.cantidad == 15
    assert p.ppp("ARS") == Decimal(100)
    assert p.realizado.ars == 0
    with pytest.raises(inv.OperacionInvalida):
        inv.calcular([op("compra", 1, 1), op("ajuste", -2, 0, f=date(2026, 2, 1))])


def test_bono_cotiza_cada_100():
    p = inv.calcular([op("compra", 1000, 60, clase="bono", ticker="BON1", moneda="USD", tc=1000)])["BON1"]
    assert p.costo.usd == Decimal(600)
    assert p.ppp("USD") == Decimal(60)
    p.precio, p.precio_moneda, p.mep = Decimal(66000), "ARS", Decimal(1000)
    assert p.no_realizado.usd == Decimal(60)


def test_no_vende_mas_de_lo_que_tiene():
    with pytest.raises(inv.OperacionInvalida):
        inv.calcular([op("compra", 5, 10, f=date(2026, 2, 1)), op("venta", 5, 10, f=date(2026, 1, 1))])
    with pytest.raises(inv.OperacionInvalida):
        inv.calcular([op("compra", 5, 10), op("venta", 6, 10)])


def test_csv():
    ops = inv.parsear_csv(
        "fecha;tipo;ticker;clase;moneda;cantidad;precio;comision;tipo_cambio;id_origen\n"
        "10/03/2026;compra;aaa;cedear;USD;100;12,5;1;1.250,00;x:1\n"
        "2026-04-01;v;AAA;cedear;ARS;40;13;;;x:2\n"
        "2026-04-02;ajuste;AAA;cedear;ARS;60;;;;\n", "u")
    assert [o.tipo for o in ops] == ["compra", "venta", "ajuste"]
    assert ops[0].ticker == "AAA" and ops[0].precio == Decimal("12.5") and ops[0].fecha == date(2026, 3, 10)
    assert ops[0].tipo_cambio == Decimal(1250) and ops[0].id_origen == "x:1"
    assert ops[1].comision == 0 and ops[1].tipo_cambio is None
    assert ops[2].precio == 0 and ops[2].id_origen is None
    sin_encabezado = inv.parsear_csv("2026-01-02\tcompra\tBBB\taccion\tUSD\t1\t1.615", "u")
    assert sin_encabezado[0].precio == Decimal("1.615")
    assert inv.a_decimal("0.625") == Decimal("0.625") and inv.a_decimal("1.234,5") == Decimal("1234.5")
    assert inv.a_decimal("12.500.000") == Decimal(12500000)
    with pytest.raises(inv.OperacionInvalida, match="Fila 1"):
        inv.parsear_csv("2026-01-02;regalo;BBB;accion;ARS;1;1", "u")


def test_parsear_mercado():
    assert inv.parsear_mercado([{"symbol": "aaa", "c": 10.5}, {"symbol": "X"}, {"c": 1}]) == {"AAA": Decimal("10.5")}


@pytest.fixture
def entorno(tmp_path):
    s = Settings(data_dir=tmp_path)
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    db = make_session_factory(f"sqlite:///{s.db_path}")()
    db.add(IndiceValor(indice="USD_MEP", fecha=date(2026, 1, 2), valor=Decimal(1000)))
    db.commit()
    return db, TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)


def cargar(client, **kw):
    datos = {"fecha": "2026-01-10", "tipo": "compra", "ticker": "QQQX", "clase": "accion", "moneda": "ARS",
             "cantidad": "10", "precio": "1.000,50", "comision": "100"} | kw
    return client.post("/personal/inversiones", data=datos, headers=ANA)


def test_flujo_web_y_privacidad(entorno):
    db, client = entorno
    assert client.get("/personal/inversiones", headers=ANA).status_code == 200
    assert cargar(client).status_code == 303
    assert cargar(client, tipo="venta", cantidad="4", precio="2", moneda="USD", fecha="2026-02-01").status_code == 303
    r = cargar(client, tipo="venta", cantidad="100", fecha="2026-02-02")
    assert r.status_code == 200 and "supera la tenencia" in r.text
    r = client.post("/personal/inversiones/precio", data={"ticker": "QQQX", "moneda": "ARS", "precio": "1500"},
                    headers=ANA)
    assert r.status_code == 303
    pagina = client.get("/personal/inversiones", headers=ANA).text
    assert "Tenencia" in pagina and "QQQX" in pagina and "Ventas y resultado realizado" in pagina
    assert "US$ 9,00" in pagina  # valor: 6 × 1500 / 1000
    # Beto no ve nada de Ana ni puede borrar sus operaciones
    assert "QQQX" not in client.get("/personal/inversiones", headers=BETO).text
    ids = [o.id for o in db.query(OperacionInversion).order_by(OperacionInversion.fecha)]
    assert client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=BETO).status_code == 404
    r = client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=ANA)
    assert "Borrá antes la venta" in r.text
    assert client.post(f"/personal/inversiones/{ids[1]}/borrar", headers=ANA).status_code == 303
    assert client.post(f"/personal/inversiones/{ids[0]}/borrar", headers=ANA).status_code == 303


def test_importar_sin_duplicar(entorno):
    _, client = entorno
    r = client.post("/personal/inversiones/importar", headers=ANA,
                    data={"texto": "2026-01-02;compra;BBB;accion;ARS;5;100;0;;i:1\n"
                                   "2026-01-03;venta;BBB;accion;ARS;9;100;0;;i:2"})
    assert "supera la tenencia" in r.text
    archivo = ("fecha;tipo;ticker;clase;moneda;cantidad;precio;comision;tipo_cambio;id_origen\n"
               "2026-01-02;compra;BBB;accion;ARS;5;100;0;;i:1\n2026-01-03;venta;BBB;accion;USD;2;0,12;0;;i:2\n")
    r = client.post("/personal/inversiones/importar", headers=ANA,
                    files={"archivo": ("iol.csv", archivo.encode(), "text/csv")})
    assert "Importadas 2 operaciones" in r.text
    archivo += "2026-01-04;compra;BBB;accion;ARS;1;100;0;;i:3\n"
    r = client.post("/personal/inversiones/importar", headers=ANA,
                    files={"archivo": ("iol.csv", archivo.encode(), "text/csv")})
    assert "Importadas 1 operaciones. 2 ya estaban" in r.text


def test_actualizar_precios(entorno):
    db, _ = entorno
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
    assert db.get(PrecioActivo, ("AL30", "ARS")).precio == Decimal(90000)


def test_dividendos_rentas_y_amortizacion():
    ops = [
        op("compra", 1000, 50, clase="bono", ticker="BON2", moneda="USD", tc=1000),  # costo US$ 500
        op("renta", 0, 10, clase="bono", ticker="BON2", moneda="USD", f=date(2026, 2, 1), tc=1100),
        op("amortizacion", 0, 100, clase="bono", ticker="BON2", moneda="USD", f=date(2026, 3, 1), tc=1200),
        op("dividendo", 0, 2000, ticker="ACC", f=date(2026, 3, 1), tc=1000),
        op("dividendo", 0, -20, ticker="ACC", f=date(2026, 3, 2), tc=1000),  # cargo en pesos
    ]
    pos = inv.calcular(ops)
    b = pos["BON2"]
    assert b.cobrado.usd == 10 and b.cobrado.ars == 11000
    assert b.costo.usd == 400 and b.amortizado.usd == 100
    assert b.ppp("USD") == 40
    b.precio, b.precio_moneda, b.mep = Decimal(42), "USD", Decimal(1000)
    assert b.total.usd == Decimal(30)  # 20 de precio + 10 de renta
    a = pos["ACC"]
    assert a.cantidad == 0 and a.cobrado.ars == 1980 and a.total.usd == Decimal("1.98")
    anios = inv.cobros_por_anio(ops)
    assert anios[0][0] == 2026 and anios[0][1].usd == Decimal("11.98") and anios[0][2].usd == 100
    filas = inv.parsear_csv("fecha;tipo;ticker;moneda;precio\n2026-01-05;Amortización;BON2;USD;3,5\n"
                            "2026-01-06;dividendo;ACC;ARS;-1", "u")
    assert filas[0].tipo == "amortizacion" and filas[0].cantidad == 0 and filas[1].precio == -1
    with pytest.raises(inv.OperacionInvalida):
        inv.parsear_csv("fecha;tipo;ticker;precio\n2026-01-05;renta;BON2;0", "u")
