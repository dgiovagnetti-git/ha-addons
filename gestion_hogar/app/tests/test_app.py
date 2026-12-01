from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from gestion_hogar.alquiler import monto_del_mes, proyectar
from gestion_hogar.config import Settings
from gestion_hogar.indices import Serie, sumar_meses
from gestion_hogar.main import crear_app
from gestion_hogar.models import Contrato, Cuenta, Factura, IndiceValor, Reparto, RepartoParte
from gestion_hogar.tareas import enviar_avisos, generar_gastos

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/api/hassio_ingress/abc"}
BETO = {"X-Remote-User-Id": "u-beto", "X-Remote-User-Display-Name": "Beto", "X-Ingress-Path": "/api/hassio_ingress/abc"}


@pytest.fixture
def entorno(tmp_path):
    s = Settings(data_dir=tmp_path, notify_service="notify.mobile_app_prueba", dias_aviso=[5, 1])
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    # TestClient se presenta como "testclient"; simulamos que viene del Supervisor
    client = TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)
    return s, app, client


def _session(app_settings):
    from gestion_hogar.models import make_session_factory
    return make_session_factory(f"sqlite:///{app_settings.db_path}")()


# ---------- índices y alquiler ----------

def test_sumar_meses_fin_de_mes():
    assert sumar_meses(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert sumar_meses(date(2026, 11, 15), 3) == date(2027, 2, 15)


def test_proyeccion_icl_exacta():
    serie = Serie.desde_pares("ICL", [(date(2025, 3, 1), Decimal("20")), (date(2026, 3, 1), Decimal("30"))])
    tramos = proyectar(date(2025, 3, 1), 24, Decimal("100000"), "ICL", 12, serie)
    assert [t.monto for t in tramos] == [Decimal("100000.00"), Decimal("150000.00")]
    assert tramos[1].estimado is False


def test_proyeccion_ipc_con_rezago_y_estimado():
    pares = [(date(2025, m, 1), Decimal(100 + m)) for m in range(1, 13)]
    serie = Serie.desde_pares("IPC", pares)
    # Aumento trimestral desde abril 2025, rezago 1: usa IPC marzo / IPC diciembre 2024 (no existe)
    tramos = proyectar(date(2025, 7, 1), 12, Decimal("1000"), "IPC", 3, serie, rezago_ipc=1)
    # 2.º tramo: oct 2025 -> IPC sep (109) / IPC jun (106)
    assert tramos[1].monto == (Decimal("1000") * Decimal(109) / Decimal(106)).quantize(Decimal("0.01"))
    assert tramos[1].estimado is False
    # 4.º tramo: abr 2026 -> IPC mar 2026, que no existe: estimado
    assert tramos[3].estimado is True
    assert tramos[3].monto > tramos[2].monto


def test_monto_del_mes():
    tramos = proyectar(date(2025, 6, 1), 24, Decimal("500"), "FIJO", 12, None)
    assert monto_del_mes(tramos, 2026, 7, 1).numero == 2
    assert monto_del_mes(tramos, 2027, 7, 1) is None


# ---------- web ----------

def test_sin_ingress_rechaza(entorno):
    _, _, client = entorno
    assert client.get("/").status_code == 401


def test_ip_externa_rechaza(entorno):
    _, app, _ = entorno
    otro = TestClient(app, client=("10.0.0.5", 1234))
    assert otro.get("/", headers=ANA).status_code == 403


def test_flujo_completo_y_visibilidad(entorno):
    s, app, client = entorno
    assert client.get("/", headers=ANA).status_code == 200
    assert client.get("/", headers=BETO).status_code == 200  # crea a Beto

    # Propiedad y reparto 50/50
    r = client.post("/propiedades", data={"nombre": "Casa"}, headers=ANA, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/api/hassio_ingress/abc/")
    r = client.post("/repartos", data={"nombre": "BP 50/50", "pct_u-ana": "50", "pct_u-beto": "50"}, headers=ANA,
                    follow_redirects=False)
    assert r.status_code == 303

    with _session(s) as db:
        rep = db.query(Reparto).filter_by(nombre="BP 50/50").one()
        solo_ana = db.query(Reparto).filter_by(nombre="Solo Ana").one()
        rep_id, solo_id = rep.id, solo_ana.id

    client.post("/cuentas", data={"proveedor": "EPEC", "tipo": "servicio", "propiedad_id": "1",
                                  "reparto_id": rep_id, "fuente": "mail"}, headers=ANA)
    client.post("/cuentas", data={"proveedor": "EPEC", "alias": "depto", "tipo": "servicio",
                                  "reparto_id": solo_id}, headers=ANA)
    with _session(s) as db:
        cuentas = db.query(Cuenta).order_by(Cuenta.id).all()
        compartida, privada = cuentas[0].id, cuentas[1].id

    venc = (date.today() + timedelta(days=5)).isoformat()
    pdf = ("factura.pdf", b"%PDF-1.4 prueba", "application/pdf")
    r = client.post("/facturas", data={"cuenta_id": compartida, "periodo": "2026-11", "vencimiento": venc,
                                       "monto": "60.000,50"}, files={"archivo": pdf}, headers=ANA,
                    follow_redirects=False)
    assert r.status_code == 303
    client.post("/facturas", data={"cuenta_id": privada, "periodo": "2026-11", "vencimiento": venc,
                                   "monto": "15000.00"}, headers=ANA)

    with _session(s) as db:
        f_comp = db.query(Factura).filter_by(cuenta_id=compartida).one()
        f_priv = db.query(Factura).filter_by(cuenta_id=privada).one()
        assert f_comp.monto == Decimal("60000.50")

    # Beto ve la compartida y no la privada
    assert client.get(f"/facturas/{f_comp.id}", headers=BETO).status_code == 200
    assert client.get(f"/facturas/{f_priv.id}", headers=BETO).status_code == 404
    assert client.get(f"/archivos/factura/{f_comp.id}", headers=BETO).content == b"%PDF-1.4 prueba"
    inicio_v = client.get("/", headers=BETO).text
    assert "30.000,25" in inicio_v  # mi parte = 50 %
    assert "15.000,00" not in inicio_v

    # Avisos: 5 días antes, una sola vez, a un único servicio aunque sean dos personas
    with _session(s) as db:
        assert enviar_avisos(db, s, date.today()) == 2
        assert enviar_avisos(db, s, date.today()) == 0

    # Pago con comprobante
    r = client.post(f"/facturas/{f_comp.id}/pagar", data={"fecha": date.today().isoformat(), "monto": "60000,50",
                                                          "medio": "Mercado Pago"},
                    files={"comprobante": ("comp.png", b"png", "image/png")}, headers=BETO,
                    follow_redirects=False)
    assert r.status_code == 303
    with _session(s) as db:
        f = db.get(Factura, f_comp.id)
        assert f.pagada and f.pagos[0].usuario_id == "u-beto"

    # Archivos no permitidos
    r = client.post(f"/facturas/{f_priv.id}/pagar", data={"fecha": "2026-11-30", "monto": "1"},
                    files={"comprobante": ("x.exe", b"MZ", "application/octet-stream")}, headers=ANA)
    assert r.status_code == 400


def test_reparto_debe_sumar_100(entorno):
    _, _, client = entorno
    client.get("/", headers=ANA)
    r = client.post("/repartos", data={"nombre": "mal", "pct_u-ana": "60"}, headers=ANA)
    assert r.status_code == 400


def test_alquiler_genera_factura_mensual(entorno):
    s, _, client = entorno
    client.get("/", headers=ANA)
    with _session(s) as db:
        solo = db.query(Reparto).one()
        c = Cuenta(proveedor="Alquiler", tipo="alquiler", reparto_id=solo.id)
        db.add(c)
        db.flush()
        hoy = date(2026, 11, 30)
        db.add_all([
            IndiceValor(indice="ICL", fecha=date(2025, 12, 1), valor=Decimal("25")),
            IndiceValor(indice="ICL", fecha=date(2026, 12, 1), valor=Decimal("37.5")),
        ])
        db.add(Contrato(cuenta_id=c.id, fecha_inicio=date(2025, 12, 1), duracion_meses=24,
                        monto_inicial=Decimal("1000000"), indice="ICL", meses_actualizacion=12, dia_vencimiento=10))
        db.commit()
        assert generar_gastos(db, hoy) == 2  # noviembre y diciembre
        assert generar_gastos(db, hoy) == 0
        montos = {f.periodo: f.monto for f in db.query(Factura).all()}
        assert montos["2026-11"] == Decimal("1000000.00")
        assert montos["2026-12"] == Decimal("1500000.00")
    r = client.get("/alquileres/1", headers=ANA)
    assert r.status_code == 200 and "1.500.000,00" in r.text


def test_importar_excel(entorno):
    s, _, client = entorno
    client.get("/", headers=ANA)
    wb = Workbook()
    ws = wb.active
    ws.title = "Gastos"
    ws.append([None, "Alquiler", None, "Naranja", None, "EPEC", None, "Total"])
    ws.append(["Enero", 461399, None, 15843.11, None, 62708, None, 539950.11])
    ws.append(["Febrero", 461399, None, 15916.44, None, None, None, 477315.44])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/importar", data={"hoja": "Gastos", "anio": "2026"},
                    files={"archivo": ("g.xlsx", buf.getvalue(), "application/vnd.ms-excel")}, headers=ANA)
    assert r.status_code == 200 and "Naranja" in r.text and "Total</td>" not in r.text
    token = r.text.split('name="token" value="')[1].split('"')[0]
    with _session(s) as db:
        rep = db.query(Reparto).one().id
    datos = {"token": token, "hoja": "Gastos", "anio": "2026", "reparto_id": rep,
             "col_0": "nueva", "col_1": "nueva", "col_2": "ignorar"}
    r = client.post("/importar/confirmar", data=datos, headers=ANA, follow_redirects=False)
    assert r.status_code == 303
    with _session(s) as db:
        assert db.query(Factura).count() == 4
        assert all(f.pagada for f in db.query(Factura).all())
        tipos = {c.proveedor: c.tipo for c in db.query(Cuenta).all()}
        assert tipos == {"Alquiler": "alquiler", "Naranja": "tarjeta"}


def test_todas_las_paginas_cargan(entorno):
    _, _, client = entorno
    for ruta in ["/", "/facturas", "/facturas/nueva", "/cuentas", "/cuentas/nueva", "/propiedades",
                 "/repartos", "/fijos", "/alquileres", "/importar", "/perfil"]:
        r = client.get(ruta, headers=ANA)
        assert r.status_code == 200, ruta
        assert 'href="/api/hassio_ingress/abc/static/style.css?v=' in r.text


# ---------- página por cuenta ----------

def test_resumen_de_cuenta():
    from gestion_hogar.models import Pago
    from gestion_hogar.resumen_cuenta import resumir

    hoy = date(2026, 12, 1)

    def fac(periodo, monto, pagada=None):
        y, m = int(periodo[:4]), int(periodo[5:7])
        f = Factura(cuenta_id=1, periodo=periodo, vencimiento=date(y, m, 10), monto=Decimal(monto), archivo="")
        if pagada:
            f.pagos = [Pago(fecha=pagada, monto=Decimal(monto), comprobante="")]
        return f

    facturas = [
        fac("2025-11", "10000", date(2025, 11, 5)),
        fac("2026-01", "12000", date(2026, 1, 20)),  # pagada tarde
        fac("2026-10", "14000", date(2026, 10, 1)),
        fac("2026-11", "15000", date(2026, 11, 2)),
        fac("2026-11", "1000", date(2026, 11, 2)),  # dos facturas el mismo mes se suman
        fac("2026-12", "18000"),
    ]
    ipc = Serie.desde_pares("IPC", [(date(2025, 11, 1), Decimal(100)), (date(2026, 11, 1), Decimal(130))])
    r = resumir(facturas, hoy, Decimal(50), ipc)
    assert r.mensual[-2] == ("2026-11", Decimal("16000"))
    assert r.ultimo == ("2026-12", Decimal("18000"))
    assert round(r.variacion, 1) == Decimal("12.5")
    # Interanual: dic 2026 no tiene factura un año antes; nov 2026 sí (16000 vs 10000) y tiene IPC
    assert r.interanual_periodo == "2026-11" and r.interanual == Decimal(60) and r.ipc_interanual == Decimal(30)
    assert r.pendiente == Decimal("18000")
    assert r.pagadas_tarde == 1 and r.pagadas == 5 and r.sin_comprobante == 5
    assert r.anio_actual.total == Decimal("60000") and r.anio_actual.mi_parte == Decimal("30000")
    assert r.anio_anterior_mismo_periodo == Decimal("10000")
    assert r.total_12 == Decimal("60000") and r.promedio_12 == Decimal("15000")
    # En pesos de hoy: nov 2025 x1,3; dic 2026 todavía sin IPC queda igual
    reales = dict(r.real)
    assert reales["2025-11"] == Decimal("13000") and reales["2026-12"] == Decimal("18000")
    # Sin IPC compara igual, sin inflación
    r2 = resumir(facturas, hoy, Decimal(100))
    assert r2.interanual == Decimal(60) and r2.ipc_interanual is None and r2.real == []


def test_pagina_de_cuenta(entorno):
    s, _, client = entorno
    client.get("/", headers=ANA)
    client.get("/", headers=BETO)
    with _session(s) as db:
        solo = db.query(Reparto).filter_by(nombre="Solo Ana").one().id
    r = client.post("/cuentas", data={"proveedor": "Ecogas", "tipo": "servicio", "reparto_id": solo}, headers=ANA)
    assert r.status_code == 303
    with _session(s) as db:
        cid = db.query(Cuenta).one().id
    assert r.headers["location"].endswith(f"/cuentas/{cid}")
    vacia = client.get(f"/cuentas/{cid}", headers=ANA)
    assert vacia.status_code == 200 and "Todavía no hay facturas" in vacia.text
    for per, monto in [("2026-09", "10000"), ("2026-10", "12500"), ("2026-11", "15000")]:
        client.post("/facturas", data={"cuenta_id": cid, "periodo": per, "vencimiento": f"{per}-10",
                                       "monto": monto}, headers=ANA)
    with _session(s) as db:
        fid = db.query(Factura).filter_by(periodo="2026-10").one().id
    client.post(f"/facturas/{fid}/pagar", data={"fecha": "2026-10-08", "monto": "12500"},
                files={"comprobante": ("c.png", b"png", "image/png")}, headers=ANA)
    t = client.get(f"/cuentas/{cid}", headers=ANA).text
    assert "Ecogas" in t and "$ 15.000,00" in t
    assert "+20,0 %" in t  # 15000 vs 12500
    assert "<svg" in t and "comprobante" in t
    assert 'class="volver" href="/api/hassio_ingress/abc/cuentas"' in t
    assert client.get(f"/cuentas/{cid}/editar", headers=ANA).status_code == 200
    assert client.get(f"/cuentas/{cid}", headers=BETO).status_code == 404
    lista = client.get("/cuentas", headers=ANA).text
    assert "$ 15.000,00" in lista and "2026-11" in lista


def test_elegir_anios():
    from gestion_hogar.anios import elegir_anios
    a = elegir_anios(None, {2025, 2026}, 2027)  # enero: el año actual aunque todavía no tenga datos
    assert a.elegidos == [2027] and a.disponibles == [2027, 2026, 2025]
    a = elegir_anios(None, {2025, 2026}, 2026)
    assert a.elegidos == [2026] and a.texto == "2026"
    a = elegir_anios("2025,2026,1999,x", {2025, 2026}, 2026)
    assert a.elegidos == [2026, 2025] and a.texto == "2026 y 2025" and a.todos  # todos los que hay
    ops = {o.anio: o.valor for o in elegir_anios("2026", {2024, 2025, 2026}, 2026).opciones}
    assert ops == {2026: "2026", 2025: "2026,2025", 2024: "2026,2024", None: "todos"}
    ops = {o.anio: o.valor for o in elegir_anios("2026,2025", {2024, 2025, 2026}, 2026).opciones}
    assert ops[2025] == "2026" and ops[2024] == "2026,2025,2024"
    t = elegir_anios("todos", {2024, 2025, 2026}, 2026)
    assert t.todos and t.elegidos == [2026, 2025, 2024] and {o.anio: o.valor for o in t.opciones}[2025] == "2025"


def test_cuenta_por_anios(entorno):
    s, _, client = entorno
    client.get("/", headers=ANA)
    with _session(s) as db:
        solo = db.query(Reparto).filter_by(nombre="Solo Ana").one().id
    client.post("/cuentas", data={"proveedor": "EPEC", "tipo": "servicio", "reparto_id": solo}, headers=ANA)
    with _session(s) as db:
        cid = db.query(Cuenta).one().id
    for per, monto in [("2025-03", "7100"), ("2025-04", "7200"), ("2026-03", "9300"), ("2026-04", "9400")]:
        client.post("/facturas", data={"cuenta_id": cid, "periodo": per, "vencimiento": f"{per}-10",
                                       "monto": monto}, headers=ANA)
    solo25 = client.get(f"/cuentas/{cid}?anios=2025", headers=ANA).text
    assert "Facturas de 2025" in solo25 and "2025-03" in solo25 and '">2026-03</a>' not in solo25 and '">2025-03</a>' in solo25
    ambos = client.get(f"/cuentas/{cid}?anios=2026,2025", headers=ANA).text
    assert "Evolución de 2026 y 2025" in ambos
    assert ">2025</text>" in ambos and ">2026</text>" in ambos  # una línea por año en la leyenda
    assert "ene 25" not in ambos  # eje solo con meses
    lista = client.get("/cuentas?anios=2025", headers=ANA).text
    assert "Total 2025" in lista and "$ 14.300,00" in lista
    assert client.get("/personal/graficos?anios=2025", headers=ANA).status_code == 200
