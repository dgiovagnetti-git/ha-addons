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
        assert 'href="/api/hassio_ingress/abc/static/style.css"' in r.text
