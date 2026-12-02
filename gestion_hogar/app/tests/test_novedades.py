"""Pruebas de 0.10.0: alertas, cierre de mes, descargas, vencimientos, calendario y sensores, rendimiento real.

Todos los datos son inventados.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from gestion_hogar import inversiones as inv
from gestion_hogar.alertas import aumento, cadencia, faltante
from gestion_hogar.config import Settings
from gestion_hogar.ha import armar_ics, estado_mes, sensores, slug
from gestion_hogar.indices import Serie
from gestion_hogar.main import crear_app
from gestion_hogar.mes import cerrar, texto_resumen
from gestion_hogar.models import (
    AvisoEnviado,
    AvisoUsuario,
    CalendarioToken,
    Cuenta,
    Factura,
    IndiceValor,
    Pago,
    Propiedad,
    Reparto,
    RepartoParte,
    Usuario,
    Vencimiento,
    make_session_factory,
)
from gestion_hogar.tareas import (
    avisar_aumentos,
    avisar_faltantes,
    avisar_vencimientos,
    enviar_avisos,
    resumen_mensual,
)

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/ing"}
BETO = {"X-Remote-User-Id": "u-beto", "X-Remote-User-Display-Name": "Beto", "X-Ingress-Path": "/ing"}


@pytest.fixture
def entorno(tmp_path):
    s = Settings(data_dir=tmp_path, notify_service="notify.prueba", dias_aviso=[5, 1])
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    client = TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)
    client.get("/", headers=ANA)
    client.get("/", headers=BETO)
    return s, client, make_session_factory(f"sqlite:///{s.db_path}")


def _cuenta(db, nombre="Ecogas", tipo="servicio", propiedad=None, compartida=False) -> Cuenta:
    if compartida:
        r = Reparto(nombre="50/50")
        r.partes += [RepartoParte(usuario_id="u-ana", porcentaje=Decimal(50)),
                     RepartoParte(usuario_id="u-beto", porcentaje=Decimal(50))]
        db.add(r)
        db.flush()
    else:
        r = db.query(Reparto).filter_by(nombre="Solo Ana").one()
    c = Cuenta(proveedor=nombre, tipo=tipo, reparto_id=r.id, propiedad_id=propiedad)
    db.add(c)
    db.flush()
    return c


def _fact(db, c, periodo, monto, venc=None, origen="manual", creada=None) -> Factura:
    y, m = int(periodo[:4]), int(periodo[5:])
    f = Factura(cuenta_id=c.id, periodo=periodo, vencimiento=venc or date(y, m, 15), monto=Decimal(monto),
                origen=origen)
    if creada:
        f.creada = creada
    db.add(f)
    db.flush()
    return f


# ---------- alertas (puras) ----------

class _F:
    def __init__(self, periodo, monto=100, venc=None, origen="manual", tipo="servicio", fid=None):
        self.periodo, self.monto, self.origen, self.id = periodo, Decimal(monto), origen, fid
        self.vencimiento = venc or date(int(periodo[:4]), int(periodo[5:]), 15)
        self.cuenta = type("C", (), {"tipo": tipo, "activa": True, "nombre": "X"})()


def test_cadencia_mensual_bimestral_y_poca_historia():
    assert cadencia([_F("2026-07"), _F("2026-08"), _F("2026-09"), _F("2026-10")]) == 1
    assert cadencia([_F("2026-03"), _F("2026-05"), _F("2026-07"), _F("2026-09")]) == 2
    assert cadencia([_F("2026-09"), _F("2026-10")]) is None


def test_faltante_aparece_unos_dias_antes_y_se_va_tras_un_ciclo():
    fs = [_F("2026-08"), _F("2026-09"), _F("2026-10")]  # vencen el 15
    c = fs[0].cuenta
    assert faltante(c, fs, date(2026, 11, 11)) is None  # todavía falta
    x = faltante(c, fs, date(2026, 11, 12))
    assert x and x.periodo == "2026-11" and x.esperada == date(2026, 11, 15)
    assert faltante(c, fs, date(2026, 12, 15)) is None  # pasó un ciclo entero
    # Las generadas por la app (gastos fijos, alquileres) no cuentan
    assert faltante(c, [_F(p, origen="fijo") for p in ("2026-08", "2026-09", "2026-10")], date(2026, 11, 14)) is None


def test_aumento_ajusta_por_ipc_y_respeta_umbral():
    previas = [_F("2026-07", 100, fid=1), _F("2026-08", 100, fid=2), _F("2026-09", 100, fid=3)]
    nueva = _F("2026-10", 160, fid=4)
    assert aumento(nueva, previas, None, Decimal(30)).porcentaje == Decimal(60)
    assert aumento(_F("2026-10", 120, fid=4), previas, None, Decimal(30)) is None
    # Con 10 % de inflación mensual las anteriores valen más: 160 ya no es tanto
    ipc = Serie.desde_pares("IPC", [(date(2026, m, 1), Decimal(100) * Decimal("1.1") ** (m - 7)) for m in range(7, 11)])
    a = aumento(nueva, previas, ipc, Decimal(30))
    assert a and a.ajustado_ipc and a.porcentaje < Decimal(60)
    assert aumento(_F("2026-10", 160, tipo="tarjeta", fid=4), previas, None, Decimal(30)) is None


# ---------- avisos ----------

def test_aviso_vencida_y_faltante_y_aumento(entorno):
    s, _, SF = entorno
    hoy = date(2026, 11, 16)
    with SF() as db:
        c = _cuenta(db)
        for p in ("2026-08", "2026-09"):
            _fact(db, c, p, 100)
        f = _fact(db, c, "2026-10", 200, creada=datetime(2026, 11, 10))
        abierta = _fact(db, _cuenta(db, "EPEC"), "2026-11", 50, venc=date(2026, 11, 15))
        db.commit()
        assert enviar_avisos(db, s, hoy) == 1  # venció ayer
        assert db.get(AvisoEnviado, (abierta.id, "vencida:2026-11-15"))
        assert avisar_faltantes(db, s, hoy) == 1  # falta la de noviembre de Ecogas
        assert avisar_faltantes(db, s, hoy) == 0
        assert avisar_aumentos(db, s, hoy) == 1  # 200 contra 100
        assert db.get(AvisoEnviado, (f.id, "aumento"))
        assert avisar_aumentos(db, s, hoy) == 0


def test_borrar_factura_con_avisos(entorno):
    s, client, SF = entorno
    with SF() as db:
        f = _fact(db, _cuenta(db), "2026-11", 10)
        db.add(AvisoEnviado(factura_id=f.id, clave="5d:x"))
        db.commit()
        fid = f.id
    assert client.post(f"/facturas/{fid}/borrar", headers=ANA).status_code == 303
    with SF() as db:
        assert db.get(Factura, fid) is None


def test_inicio_muestra_alertas(entorno):
    s, client, SF = entorno
    hoy = date.today()
    with SF() as db:
        c = _cuenta(db)
        for i in (3, 2, 1):
            d = (hoy.replace(day=1) - timedelta(days=1))
            for _ in range(i - 1):
                d = d.replace(day=1) - timedelta(days=1)
            _fact(db, c, f"{d.year:04d}-{d.month:02d}", 100, venc=d.replace(day=min(hoy.day, 28)))
        db.commit()
    r = client.get("/", headers=ANA)
    assert r.status_code == 200 and "no llegó" in r.text


# ---------- cierre de mes ----------

def test_cierre_por_propiedad_contra_anio_anterior_y_presupuesto(entorno):
    s, client, SF = entorno
    with SF() as db:
        casa = Propiedad(nombre="Casa")
        db.add(casa)
        db.flush()
        c = _cuenta(db, propiedad=casa.id, compartida=True)
        _fact(db, c, "2025-10", 1000)
        f = _fact(db, c, "2026-10", 3000)
        db.add_all([IndiceValor(indice="IPC", fecha=date(2025, 10, 1), valor=Decimal(100)),
                    IndiceValor(indice="IPC", fecha=date(2026, 10, 1), valor=Decimal(200))])
        db.commit()
        from gestion_hogar.indices import cargar_serie
        facturas = db.query(Factura).all()
        cc = cerrar(facturas, "u-ana", "2026-10", date(2026, 11, 2), cargar_serie(db, "IPC"), {casa.id: Decimal(1000)})
        g = cc.grupos[0]
        assert g.mi_parte == Decimal(1500) and g.anterior == Decimal(500) and g.anterior_real == Decimal(1000)
        assert g.variacion_real == Decimal(50) and g.uso_presupuesto == Decimal(150)
        assert cc.inflacion == Decimal(100)
        assert "Tu parte de octubre 2026" in texto_resumen(cc)
        assert resumen_mensual(db, s, date(2026, 11, 2)) == 2  # Ana y Beto comparten la cuenta
        assert db.get(AvisoUsuario, ("u-ana", "mes:2026-10"))
        assert resumen_mensual(db, s, date(2026, 11, 2)) == 0
        casa_id = casa.id
    r = client.post("/mes/presupuesto", data={f"p_{casa_id}": "1.000,00", "p_0": "", "mes": "2026-10"}, headers=ANA)
    assert r.status_code == 303
    r = client.get("/mes?mes=2026-10", headers=ANA)
    assert r.status_code == 200 and "Casa" in r.text and "150,0 %" in r.text


# ---------- descargas ----------

def test_zip_comprobantes_de_una_propiedad(entorno):
    s, client, SF = entorno
    (s.archivos_dir / "c1.pdf").write_bytes(b"%PDF uno")
    (s.archivos_dir / "c2.png").write_bytes(b"png dos")
    (s.archivos_dir / "f1.pdf").write_bytes(b"%PDF factura")
    with SF() as db:
        depto = Propiedad(nombre="Depto 9/J")
        otra = Propiedad(nombre="Otra")
        db.add_all([depto, otra])
        db.flush()
        f1 = _fact(db, _cuenta(db, "Expensas", "expensas", depto.id), "2026-11", 100)
        f1.archivo = "f1.pdf"
        f1.pagos.append(Pago(fecha=date(2026, 11, 5), monto=Decimal(100), comprobante="c1.pdf"))
        f2 = _fact(db, _cuenta(db, "Rentas", "impuesto", depto.id), "2026-10", 50)
        f2.pagos.append(Pago(fecha=date(2026, 11, 8), monto=Decimal(50), comprobante="c2.png"))
        _fact(db, _cuenta(db, "Muni", "impuesto", otra.id), "2026-11", 70)
        db.commit()
        pid = depto.id
    r = client.get(f"/exportar/comprobantes.zip?mes=2026-11&propiedad_id={pid}", headers=ANA)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    nombres = z.namelist()
    assert any("comprobante" in n and n.endswith(".pdf") for n in nombres) and "resumen.csv" in nombres
    assert not any("factura" in n for n in nombres)  # sin la casilla de facturas
    assert len(nombres) == 2 and "Muni" not in z.read("resumen.csv").decode("utf-8-sig")
    # Por fecha de pago entra también la de Rentas (período octubre, pagada en noviembre), y con facturas
    r = client.get(f"/exportar/comprobantes.zip?mes=2026-11&propiedad_id={pid}&criterio=pago&facturas=1", headers=ANA)
    nombres = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert len(nombres) == 4
    # Beto no ve nada de Ana
    r = client.get(f"/exportar/comprobantes.zip?mes=2026-11&propiedad_id={pid}", headers=BETO)
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["resumen.csv"]
    # Año completo, con carpetas
    r = client.get("/exportar/anio.zip?anio=2026", headers=ANA)
    nombres = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert any(n.startswith("Depto 9-J/Expensas/") for n in nombres)
    assert client.get("/exportar", headers=ANA).status_code == 200
    assert client.get("/exportar/comprobantes.zip?mes=2026-13", headers=ANA).status_code == 400


# ---------- vencimientos ----------

def test_vencimientos_alta_aviso_y_renovacion(entorno):
    s, client, SF = entorno
    hoy = date.today()
    r = client.post("/vencimientos", data={"titulo": "VTV", "categoria": "vtv",
                                           "fecha": (hoy + timedelta(days=15)).isoformat(),
                                           "repetir_meses": "12", "dias_aviso": "15"}, headers=ANA)
    assert r.status_code == 303
    with SF() as db:
        v = db.query(Vencimiento).one()
        assert avisar_vencimientos(db, s, hoy) == 1
        assert avisar_vencimientos(db, s, hoy) == 0
        vid, fecha = v.id, v.fecha
    assert "VTV" in client.get("/", headers=ANA).text  # en "Otros vencimientos"
    assert "<strong>VTV" not in client.get("/vencimientos", headers=BETO).text
    assert client.post(f"/vencimientos/{vid}/renovar", headers=BETO).status_code == 404
    assert client.post(f"/vencimientos/{vid}/renovar", headers=ANA).status_code == 303
    with SF() as db:
        assert db.get(Vencimiento, vid).fecha.year == fecha.year + 1


# ---------- calendario y sensores ----------

def test_calendario_ics_con_clave(entorno):
    s, client, SF = entorno
    with SF() as db:
        _fact(db, _cuenta(db, "Aguas Cordobesas, bimestral"), f"{date.today():%Y-%m}", 1234, venc=date.today())
        db.commit()
    assert client.post("/perfil/calendario", headers=ANA).status_code == 303
    with SF() as db:
        token = db.get(CalendarioToken, "u-ana").token
    assert "Calendario remoto" in client.get("/perfil", headers=ANA).text
    # Se pide sin ingress (desde HA), solo con la clave
    otro = TestClient(client.app, client=("172.30.32.1", 1))
    r = otro.get(f"/calendario/{token}.ics")
    assert r.status_code == 200 and r.text.startswith("BEGIN:VCALENDAR") and "Aguas Cordobesas\\, bimestral" in r.text
    assert otro.get("/calendario/" + "x" * 40 + ".ics").status_code == 404


def test_ics_pliega_lineas_largas():
    c = type("C", (), {"proveedor": "P" * 120, "nombre": "N"})()
    f = type("F", (), {"id": 1, "cuenta": c, "monto": Decimal(1), "periodo": "2026-11", "vencimiento": date(2026, 11, 1),
                       "vencimiento_2": None, "monto_2": None, "pagada": False,
                       "estado": lambda self, h: "pendiente"})()
    ics = armar_ics([f], [], date(2026, 11, 1), datetime(2026, 11, 1))
    assert all(len(linea.encode()) <= 75 for linea in ics.split("\r\n"))


def test_sensores_por_usuario():
    u = Usuario(id="x", nombre="José Luis")
    assert slug(u.nombre) == "jose_luis"
    e = estado_mes([], "x", date(2026, 11, 1))
    ids = sensores(u, e, date(2026, 11, 1))
    assert set(ids) == {"sensor.hogar_jose_luis_a_pagar_mes", "sensor.hogar_jose_luis_vencidas",
                        "sensor.hogar_jose_luis_proximo_vencimiento"}
    assert ids["sensor.hogar_jose_luis_a_pagar_mes"]["state"] == "0.00"


# ---------- inversiones: rendimiento contra inflación ----------

def _op(tipo, cant, precio, f, moneda="ARS", tc=None):
    return inv.OperacionInversion(usuario_id="u", fecha=f, tipo=tipo, ticker="QQQX", clase="accion", moneda=moneda,
                                  cantidad=Decimal(cant), precio=Decimal(precio), comision=Decimal(0),
                                  tipo_cambio=Decimal(tc) if tc else None)


def test_rendimiento_real_contra_ipc():
    ipc = Serie.desde_pares("IPC", [(date(2026, 1, 1), Decimal(100)), (date(2026, 6, 1), Decimal(150))])
    pos = inv.calcular([_op("compra", 10, 100, date(2026, 1, 10), tc=10),
                        _op("venta", 5, 120, date(2026, 3, 1), tc=10)], ipc=ipc, hoy=date(2026, 6, 15))
    p = pos["QQQX"]
    # Quedan 5 que costaron 500 en enero = 750 en pesos de junio
    assert p.costo_real == Decimal(750)
    p.precio, p.mep = Decimal(180), Decimal(10)  # valen 900
    assert p.rendimiento_real() == Decimal(20)
    assert p.rendimiento("ARS") == Decimal(80)
    # Sin IPC no hay rendimiento real
    sin = inv.calcular([_op("compra", 1, 1, date(2026, 1, 10))])["QQQX"]
    assert sin.rendimiento_real() is None
