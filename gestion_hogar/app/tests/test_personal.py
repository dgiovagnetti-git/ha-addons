"""Pruebas de la sección Personal. Todos los datos son inventados."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from gestion_hogar import recibos as rec
from gestion_hogar import tarjetas as tj
from gestion_hogar.config import Settings
from gestion_hogar.dolar import parsear
from gestion_hogar.graficos import Linea, lineas_svg
from gestion_hogar.main import crear_app
from gestion_hogar.models import Factura, IndiceValor, ReciboSueldo, make_session_factory

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/ing"}
BETO = {"X-Remote-User-Id": "u-beto", "X-Remote-User-Display-Name": "Beto", "X-Ingress-Path": "/ing"}

# Formato viejo: columnas PAGOS / DEDUCCIONES, sin unidad ni base
RECIBO_VIEJO = """EMPRESA DE PRUEBA SA
CALLE FALSA 123
APELLIDO Y NOMBRES CAT FUNCIÖN LEGAJO PERÏODO LIQUIDADO
PEREZ ANA E Analista 1001 Abril 2026
LUGAR DE PAGO FECHA DE PAGO FECHA DE INGRESO SUELDO CONTRIB. Y APORTES MES ANT. DEP. EN BCO.
Ciudad 04.05.2026 01.02.2020 1000.000,0 01.01.1800 Banco **********
CÓDIGO CONCEPTO HS/DÍAS PAGOS DEDUCCIONES
0100 Sueldo-Días trabajados 30,00 1.000.000,00
0263 Disponibilidad 3,00 100.000,00
/321 Aporte Jubilatorio s/su 121.000,00
/351 Ap. Ley 19032 3% s/sue 33.000,00
/361 Ap. Obra Social 3% s/su 33.000,00
/4T2 Impuesto pagado/devuelt 10.000,00-
0636 Desc Seg Opt Adic 24S c 24,00 5.000,00
Cta. Bancaria BANCO/000 TOTALES 1100.000,00 182.000,00
SON PESOS: NOVECIENTOS DIECIOCHO MIL NETO PAGADO 918.000,00
"""

# Formato nuevo: UNIDAD / BASE / MONTO
RECIBO_NUEVO = """EMPRESA DE PRUEBA SA
CALLE FALSA 123
PERIODO APELLIDO Y NOMBRES N° LEGAJO SUELDO FIJO ANTIGÜEDAD
Octubre 2026 PEREZ ANA 1001 1.200.000,00 6
FECHA INGRESO CATEGORÍA LABORAL C.U.I.L. LUGAR DE PAGO F. PAGO APORTES
01.02.2020 Analista 00-00000000-0 Ciudad 12.11.2026
CONCEPTO UNIDAD BASE MONTO
SUELDO BRUTO 1.344.000,00
CÓDIGO CONCEPTO UNIDAD BASE MONTO
0100 Sueldo-Días trabajados 30,00 1.200.000,00
0263 Disponibilidad % 12,0 1.200.000,00 144.000,00
/321 Aporte Jubilatorio s/su % 11,0 1.344.000,00 147.840,00
/351 Ap. Ley 19032 3% s/sue % 3,0 1.344.000,00 40.320,00
/361 Ap. Obra Social 3% s/su % 3,0 1.344.000,00 40.320,00
/4T2 Impuesto pagado/devuelt 20.000,00
COMPOSICION SALARIAL: Remunerativo: $ 1.344.000,00 No Remunerativo: $ Descuentos: $ 248.480,00
SUELDO NETO $ 1.095.520,00
"""

RECIBO_SAC = RECIBO_VIEJO.replace("Abril 2026", "SAC 1/2026")


# ---------- lector de recibos ----------

def test_recibo_formato_viejo():
    r = rec.leer_texto(RECIBO_VIEJO)
    assert (r.periodo, r.tipo, r.fecha_pago) == ("2026-04", "mensual", date(2026, 5, 4))
    assert r.haberes == Decimal("1100000.00")
    assert r.ganancias == Decimal("-10000.00")  # devolución
    assert r.total("descuento") == Decimal("5000.00")
    assert r.neto == Decimal("918000.00") and r.cuadra
    seguro = r.conceptos[-1]
    assert (seguro.codigo, seguro.cantidad, seguro.clase) == ("0636", Decimal("24.00"), "descuento")


def test_recibo_formato_nuevo():
    r = rec.leer_texto(RECIBO_NUEVO)
    assert (r.periodo, r.fecha_pago) == ("2026-10", date(2026, 11, 12))
    assert len(r.conceptos) == 6  # "SUELDO BRUTO" del bloque del empleador no es un concepto
    disp = r.conceptos[1]
    assert disp.descripcion == "Disponibilidad" and disp.base == Decimal("1200000.00")
    assert r.conceptos[3].descripcion == "Ap. Ley 19032 3% s/sue"
    assert r.neto == Decimal("1095520.00") and r.cuadra


def test_recibo_sac_y_neto_que_no_cuadra():
    r = rec.leer_texto(RECIBO_SAC)
    assert (r.periodo, r.tipo) == ("2026-06", "sac")
    malo = rec.leer_texto(RECIBO_VIEJO.replace("NETO PAGADO 918.000,00", "NETO PAGADO 1,00"))
    assert not malo.cuadra


def test_recibo_ilegible():
    with pytest.raises(rec.ReciboIlegible):
        rec.leer_texto("no es un recibo")
    with pytest.raises(rec.ReciboIlegible):
        rec.leer_pdf(b"no es un pdf")


# ---------- lectores de tarjetas ----------

GALICIA = """| Ya está listo el resumen de tu Tarjeta de Crédito Visa |
| • Vencimiento: 04 Dic 26 |
| • Saldo en pesos: 123.456,78 |
| • Saldo en dólares: 12,34 |
| • Pago mínimo en pesos: 20.000,00 |"""

BBVA = """| Fecha de vencimiento | 11-11-2026 |
| Saldo en pesos | 50.000,10 |
| Saldo en dólares | 0,00 |
| Pago mínimo | 49.990,00 |"""

NARANJA = ("Ya tenés disponible tu resumen de tarjeta de créditoTu total a pagar es de: $ 300.000,00 También "
           "podés elegir: La menor entrega: \n $ 45.000,00 y 11 cuotas.Tu resumen vence el 10/DIC/2026. Descargar")


def test_lectores_tarjetas():
    g = tj.leer(GALICIA, remitente="e-resumen@mensajesgalicia.com.ar")
    assert (g.emisor, g.vencimiento, g.total_ars, g.total_usd, g.minimo) == (
        "galicia", date(2026, 12, 4), Decimal("123456.78"), Decimal("12.34"), Decimal("20000.00"))
    b = tj.leer(BBVA)
    assert (b.emisor, b.vencimiento, b.total_ars, b.total_usd) == ("bbva", date(2026, 11, 11), Decimal("50000.10"), 0)
    n = tj.leer(NARANJA, asunto="Resumen de tarjeta de crédito - Vto. 10/DIC/2026")
    assert (n.emisor, n.vencimiento, n.total_ars, n.minimo) == (
        "naranja", date(2026, 12, 10), Decimal("300000.00"), Decimal("45000.00"))
    assert tj.leer("Hola, te saludamos") is None
    assert tj.emisor_de("avisos@novedades.naranjax.com") == "naranja"
    assert tj.emisor_de("alguien@otro.com") is None


# ---------- dólar y gráficos ----------

def test_parsear_dolar():
    datos = [{"casa": "bolsa", "compra": 1, "venta": 1500.5, "fecha": "2026-11-27"},
             {"casa": "bolsa", "compra": 1, "venta": 1400, "fecha": "2023-01-02"},
             {"casa": "bolsa", "fecha": "roto"}]
    assert parsear(datos, date(2024, 1, 1)) == [(date(2026, 11, 27), Decimal("1500.5"))]


def test_grafico_svg():
    assert "Todavía no hay datos" in lineas_svg([Linea("x", [])])
    svg = lineas_svg([Linea("Serie <a>", [(date(2026, 1, 1), 1), (date(2026, 3, 1), 2)])])
    assert svg.startswith("<svg") and "Serie &lt;a&gt;" in svg


# ---------- web ----------

@pytest.fixture
def entorno(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path)
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    client = TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)
    # Los PDFs de prueba llevan el texto adentro, sin pasar por pdfplumber
    monkeypatch.setattr(rec, "leer_pdf", lambda datos: rec.leer_texto(datos.decode()))
    return s, client


def _pdf(nombre, texto):
    return ("archivos", (nombre, texto.encode(), "application/pdf"))


def test_recibos_subida_repetidos_y_privacidad(entorno):
    s, client = entorno
    r = client.post("/personal/recibos", headers=ANA, files=[
        _pdf("a.pdf", RECIBO_VIEJO), _pdf("b.pdf", RECIBO_NUEVO), _pdf("c.pdf", RECIBO_VIEJO),
        _pdf("d.pdf", "basura"), ("archivos", ("e.txt", b"x", "text/plain")),
    ])
    assert r.status_code == 200
    assert r.text.count(">ok<") == 2 and r.text.count(">repetido<") == 1 and r.text.count(">error<") == 2
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        recibos = db.query(ReciboSueldo).order_by(ReciboSueldo.periodo).all()
        assert [x.periodo for x in recibos] == ["2026-04", "2026-10"]
        assert recibos[0].neto == Decimal("918000.00") and len(recibos[0].conceptos) == 7
        rid = recibos[0].id
        archivo = s.archivos_dir / "recibos" / recibos[0].archivo
    assert archivo.exists()

    assert client.get(f"/personal/recibos/{rid}", headers=ANA).status_code == 200
    assert client.get(f"/personal/recibos/{rid}/pdf", headers=ANA).status_code == 200
    # Beto no ve los recibos de Ana
    assert client.get(f"/personal/recibos/{rid}", headers=BETO).status_code == 404
    assert client.post(f"/personal/recibos/{rid}/borrar", headers=BETO).status_code == 404
    assert "918.000,00" not in client.get("/personal/recibos", headers=BETO).text

    # Reemplazar y borrar
    r = client.post("/personal/recibos", headers=ANA, data={"reemplazar": "1"}, files=[_pdf("a.pdf", RECIBO_VIEJO)])
    assert r.text.count(">ok<") == 1
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        nuevo = db.query(ReciboSueldo).filter_by(periodo="2026-04").one().id
    assert not archivo.exists()
    assert client.post(f"/personal/recibos/{nuevo}/borrar", headers=ANA).status_code == 303


def test_tarjeta_pegando_mail(entorno):
    s, client = entorno
    client.get("/", headers=ANA)
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        from gestion_hogar.models import Reparto
        solo = db.query(Reparto).filter_by(nombre="Solo Ana").one().id
    client.post("/cuentas", headers=ANA, data={"proveedor": "Visa Banco", "tipo": "tarjeta", "reparto_id": solo})
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        from gestion_hogar.models import Cuenta
        cid = db.query(Cuenta).one().id

    r = client.post("/personal/tarjetas/mail", headers=ANA, data={"cuenta_id": cid, "texto": GALICIA})
    assert r.status_code == 303
    otra = GALICIA.replace("123.456,78", "130.000,00")
    client.post("/personal/tarjetas/mail", headers=ANA, data={"cuenta_id": cid, "texto": otra})
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        f = db.query(Factura).one()  # el mismo vencimiento se actualiza, no se duplica
        assert (f.vencimiento, f.monto, f.periodo) == (date(2026, 12, 4), Decimal("130000.00"), "2026-12")
        assert "US$ 12.34" in f.notas

    r = client.post("/personal/tarjetas/mail", headers=ANA, data={"cuenta_id": cid, "texto": "nada"})
    assert r.status_code == 200 and "No reconocí" in r.text
    # Beto no puede cargar en la tarjeta de Ana
    assert client.post("/personal/tarjetas/mail", headers=BETO,
                       data={"cuenta_id": cid, "texto": GALICIA}).status_code == 404
    assert "Visa Banco" in client.get("/personal", headers=ANA).text


def test_graficos_con_datos(entorno):
    s, client = entorno
    client.post("/personal/recibos", headers=ANA, files=[
        _pdf("a.pdf", RECIBO_VIEJO), _pdf("b.pdf", RECIBO_NUEVO)])
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        for m in range(1, 12):
            db.add(IndiceValor(indice="IPC", fecha=date(2026, m, 1), valor=Decimal(100 + m)))
        db.add(IndiceValor(indice="IPC", fecha=date(2025, 12, 1), valor=Decimal(100)))
        d = date(2026, 1, 1)
        while d < date(2026, 11, 30):
            db.add(IndiceValor(indice="USD_MEP", fecha=d, valor=Decimal(1000)))
            d += timedelta(days=1)
        db.commit()
    r = client.get("/personal/graficos", headers=ANA)
    assert r.status_code == 200
    assert r.text.count('class="grafico"') == 5
    assert "Inflación acumulada vs aumento acumulado" in r.text
    assert "20.0 %" in r.text  # básico: 1.000.000 → 1.200.000


def test_paginas_personales_cargan(entorno):
    _, client = entorno
    for ruta in ["/personal", "/personal/recibos", "/personal/tarjetas", "/personal/graficos", "/personal/ganancias"]:
        r = client.get(ruta, headers=ANA)
        assert r.status_code == 200, ruta
        assert 'href="/ing/personal"' in r.text
    assert client.get("/personal").status_code == 401


# ---------- ganancias ----------

def test_escala_y_deducciones():
    from gestion_hogar import ganancias as gan
    t = gan.TABLAS[2026]
    assert gan.impuesto_escala(t, Decimal(0)) == (Decimal(0), Decimal(0))
    imp, marg = gan.impuesto_escala(t, Decimal("10000000"))
    # tramo 19 %: 1.051.718,57 + 19 % sobre (10.000.000 − 9.758.213,49)
    assert imp == (Decimal("1051718.57") + (Decimal("10000000") - Decimal("9758213.49")) * Decimal("0.19")).quantize(Decimal("0.01"))
    assert marg == Decimal("0.19")
    ded = gan.aplicar_deducciones(t, {"alquiler": Decimal("30000000"), "prepaga": Decimal("5000000"),
                                      "indumentaria": Decimal("100000")}, Decimal("40000000"))
    por = {d.rubro.clave: d for d in ded}
    assert por["alquiler"].computable == t.ganancia_no_imponible and por["alquiler"].topeado  # 40 % topeado
    assert por["prepaga"].computable == Decimal("2000000.00")  # 5 % de 40 M
    assert por["indumentaria"].computable == Decimal("100000.00") and not por["indumentaria"].topeado
    est = gan.estimar(t, Decimal("40000000"), Decimal("6000000"), {"indumentaria": Decimal("100000")}, hijos=1)
    assert est.personales == t.ganancia_no_imponible + t.deduccion_especial + t.hijo
    assert est.ahorro_por(Decimal("100000")) == (Decimal("100000") * est.alicuota_marginal).quantize(Decimal("0.01"))


def test_proyeccion_exentos_y_ajuste():
    from types import SimpleNamespace as NS

    from gestion_hogar import ganancias as gan

    def c(cod, desc, clase, monto, cant=None):
        return NS(codigo=cod, descripcion=desc, clase=clase, monto=Decimal(monto), cantidad=cant)

    def r(per, tipo, conceptos):
        hab = sum(x.monto for x in conceptos if x.clase == "haber")
        apo = sum(x.monto for x in conceptos if x.clase == "aporte")
        return NS(periodo=per, tipo=tipo, haberes=hab, aportes=apo, conceptos=conceptos,
                  ganancias=sum(x.monto for x in conceptos if x.clase == "ganancias"))

    recibos = [
        r("2026-01", "mensual", [c("0100", "Sueldo", "haber", 1000, Decimal(30)), c("0160", "Bonificación especial", "haber", 500),
                                 c("/321", "Aporte", "aporte", 110), c("/4T2", "Impuesto", "ganancias", 10)]),
        r("2026-02", "mensual", [c("0100", "Sueldo", "haber", 1000, Decimal(30)), c("/321", "Aporte", "aporte", 110),
                                 c("/40C", "Dif.imp.pago/dev. año a", "ganancias", -50), c("/4T2", "Impuesto", "ganancias", 20)]),
        r("2026-06", "sac", [c("/S02", "S.A.C.", "haber", 500), c("/325", "Aporte", "aporte", 55)]),
    ]
    p = gan.proyectar_anio(recibos, 2026, exentos={"0160"})
    assert p.retenido == Decimal(30)  # el ajuste del año anterior no cuenta
    assert p.meses_estimados == [f"2026-{m:02d}" for m in range(3, 13)]
    # 2 meses reales + 10 estimados de 1000 + SAC 1 (500) + SAC 2 estimado (500); el bono exento no suma
    assert p.bruto == Decimal(1000 * 12 + 500 + 500)
    assert gan.proyectar_anio(recibos, 2026, ultimo_mes=2, exentos=set()).bruto == Decimal(2500 + 500)


def test_pagina_ganancias(entorno):
    s, client = entorno
    r = client.get("/personal/ganancias", headers=ANA)
    assert r.status_code == 200 and "Subí tus recibos" in r.text
    client.post("/personal/recibos", headers=ANA, files=[_pdf("a.pdf", RECIBO_VIEJO), _pdf("b.pdf", RECIBO_NUEVO)])
    r = client.post("/personal/ganancias/deducciones", headers=ANA,
                    data={"anio": "2026", "rubro": "indumentaria", "monto": "150.000,00", "notas": "zapatos"})
    assert r.status_code == 303
    assert client.post("/personal/ganancias/deducciones", headers=ANA,
                       data={"anio": "2026", "rubro": "inventado", "monto": "1"}).status_code == 400
    r = client.post("/personal/ganancias/config", headers=ANA,
                    data={"anio": "2026", "hijos": "1", "exento": ["0263"]})
    assert r.status_code == 303
    r = client.get("/personal/ganancias?anio=2026", headers=ANA)
    assert r.status_code == 200
    assert "Impuesto anual estimado" in r.text and "zapatos" in r.text and "150.000,00" in r.text
    assert 'value="0263" checked' in r.text
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        from gestion_hogar.models import DeduccionGanancias
        did = db.query(DeduccionGanancias).one().id
    # Beto no ve ni borra lo de Ana
    assert "zapatos" not in client.get("/personal/ganancias?anio=2026", headers=BETO).text
    assert client.post(f"/personal/ganancias/deducciones/{did}/borrar", headers=BETO).status_code == 404
    assert client.post(f"/personal/ganancias/deducciones/{did}/borrar", headers=ANA).status_code == 303


F572_TEXTO = """RÉGIMEN DE RETENCIONES F.572 Web Carácter de la presentación:
CUIT: 00000000000
4ta. CATEGORÍA ORIGINAL
1 - Detalles de las cargas de familia
No se informaron.
2 - Importe de las ganancias liquidadas en el transcurso del período fiscal por otros empleadores o entidades
Ninguno.
3 - Deducciones y desgravaciones
Deducciones y desgravaciones $ (co9n.t2in45u)
Gastos de Adquisición de Indumentaria y Equipamiento para uso exclusivo en el lugar de trabajo $ 300.000,00
20000000001 - PROVEEDOR UNO Subtotal: $ 100.000,00
Marzo $ 100.000,00
30000000002 - PROVEEDOR DOS Subtotal: $ 200.000,00
Abril $ 200.000,00
Cuotas Médico-Asistenciales $ 1.000.000,00
30000000003 - PREPAGA SA Subtotal: $ 1.000.000,00
Enero $ 1.000.000,00
Período 2026 Continúa en página 2
Deducciones y desgravaciones $ (continuación)
4 - Otras Retenciones, Percepciones y Pagos a Cuenta
No se informaron.
Lugar y fecha: 06/10/2026
Período 2026 Pág. 2 de 2
"""


def test_lector_f572():
    from gestion_hogar import f572
    f = f572.leer_texto(F572_TEXTO)
    assert (f.anio, f.fecha, f.cargas_informadas) == (2026, "06/10/2026", False)
    assert [(r.rubro, r.monto) for r in f.rubros] == [
        ("indumentaria", Decimal("300000.00")), ("prepaga", Decimal("1000000.00"))]
    with pytest.raises(f572.F572Ilegible):
        f572.leer_texto("otro documento")


def test_importar_f572(entorno, monkeypatch):
    from gestion_hogar import f572
    s, client = entorno
    monkeypatch.setattr(f572, "leer_pdf", lambda datos: f572.leer_texto(datos.decode()))
    client.post("/personal/ganancias/deducciones", headers=ANA,
                data={"anio": "2026", "rubro": "donaciones", "monto": "5.000,00"})
    archivo = {"archivo": ("f572.pdf", F572_TEXTO.encode(), "application/pdf")}
    assert client.post("/personal/ganancias/f572", headers=ANA, files=archivo).status_code == 303
    assert client.post("/personal/ganancias/f572", headers=ANA, files=archivo).status_code == 303  # reemplaza
    with make_session_factory(f"sqlite:///{s.db_path}")() as db:
        from gestion_hogar.models import DeduccionGanancias
        filas = sorted((d.rubro, d.monto) for d in db.query(DeduccionGanancias).filter_by(usuario_id="u-ana"))
    assert filas == [("donaciones", Decimal("5000.00")), ("indumentaria", Decimal("300000.00")),
                     ("prepaga", Decimal("1000000.00"))]
    malo = {"archivo": ("x.pdf", b"nada", "application/pdf")}
    assert client.post("/personal/ganancias/f572", headers=ANA, files=malo).status_code == 400
