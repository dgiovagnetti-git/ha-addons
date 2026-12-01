"""Lectura de facturas por mail. Todos los datos son inventados."""
from __future__ import annotations

from datetime import date, datetime, UTC
from decimal import Decimal
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from gestion_hogar import correo, lectores_mail as lm
from gestion_hogar.config import Settings
from gestion_hogar.main import crear_app
from gestion_hogar.models import CorreoConfig, Cuenta, Factura, MailLeido, Reparto, make_session_factory

ANA = {"X-Remote-User-Id": "u-ana", "X-Remote-User-Display-Name": "Ana", "X-Ingress-Path": "/api/hassio_ingress/abc"}

ECOGAS_HTML = """<html><body><table>
<tr><td>PEREZ JUAN</td></tr><tr><td>CALLE FALSA 123 loc. CORDOBA</td></tr>
<tr><td><h1>Ya está disponible tu factura</h1></td></tr>
<tr><td>Total a pagar: $&nbsp;12.345,67</td></tr>
<tr><td><h3>Vence el 15/12/2026</h3></td></tr>
<tr><td>N° de cuenta: 11112222</td></tr></table></body></html>"""

EPEC_AVISO = """<p>Juan:</p><table><tr><td>Te recordamos el vencimiento de tu documento:</td></tr>
<tr><td>Titular: Perez Juan Contrato: 0123456789</td><td>depto</td><td>Vencimiento 20/12/2026</td>
<td>Saldo al Vto. $ 9.876,50</td></tr></table>"""

EPEC_PAGO = """<table><tr><td>Titular: Perez Juan Contrato: 0123456789</td><td>depto</td>
<td>Comprobante F 555</td><td>Importe $ 9.876,50</td></tr></table>"""

CONSORCIO = """Hola Juan

La administración X informa que están disponibles las expensas del consorcio
LOS ALAMOS y ya
      podés acceder al cupón de pago de tu unidad M1 L2, correspondiente a Diciembre 2026.

  Cupón de pago N° 000123 - https://app.consorcioabierto.com/pagos/cupon-expensa/abc/pdf
      1º vencimiento (16/12): $100.000,00
      2º vencimiento (05/01): $104.000,00
"""

CEDULON = """Edificio PRUEBA
Período: 12 / 2026
Calle 123 - CÓRDOBA
Cta. Cte. Nº 1234 / 5 ID: 1
Unidad: Dpto 3
Expensas Diciembre 2026 $ 50.000,00 PEREZ, Juan
Primer Vencimiento: 10/01/2027 Segundo Vencimiento: 28/01/2027
Total: $ 50.000,00 Importe: $ 50.000,00 Importe: $ 53.000,00
"""

GALICIA = "Vencimiento: 04 Ene 27\nSaldo en pesos: $ 200.000,00\nSaldo en dólares: U$S 10,00\nPago mínimo en pesos: $ 20.000,00"


def mensaje(remitente, asunto, cuerpo, html=True, para="ana@example.com", mid=None, pdf=None):
    m = EmailMessage()
    m["From"] = remitente
    m["To"] = para
    m["Subject"] = asunto
    m["Date"] = "Tue, 01 Dec 2026 10:00:00 -0300"
    m["Message-ID"] = mid or f"<{abs(hash((remitente, asunto, cuerpo)))}@example.com>"
    if html:
        m.set_content("ver versión HTML")
        m.add_alternative(cuerpo, subtype="html")
    else:
        m.set_content(cuerpo)
    if pdf:
        m.add_attachment(pdf, maintype="application", subtype="pdf", filename="cedulon.pdf")
    return m


# ---------- lectores ----------

def test_ecogas_desde_html():
    mail = correo.extraer(mensaje("Ecogas <factura_digital@ecogas.com.ar>",
                                  "ECOGAS - Factura Digital - Vencimiento: 15/12/2026", ECOGAS_HTML))
    prov, [lec] = lm.leer(mail.remitente, mail.asunto, mail.texto)
    assert prov == "ecogas"
    assert (lec.monto, lec.vencimiento, lec.identificadores) == (Decimal("12345.67"), date(2026, 12, 15), ["11112222"])


def test_epec_aviso_y_pago():
    [aviso] = lm.leer_epec("", correo.html_a_texto(EPEC_AVISO))
    assert aviso.tipo == "factura" and aviso.monto == Decimal("9876.50")
    assert aviso.vencimiento == date(2026, 12, 20) and aviso.identificadores == ["0123456789", "depto"]
    [pago] = lm.leer_epec("", correo.html_a_texto(EPEC_PAGO))
    assert pago.tipo == "pago" and pago.monto == Decimal("9876.50") and "F 555" in pago.notas


def test_consorcio_cruza_de_anio():
    [lec] = lm.leer_consorcioabierto("Expensas Diciembre - LOS ALAMOS", CONSORCIO)
    assert lec.periodo == "2026-12"
    assert lec.vencimiento == date(2026, 12, 16) and lec.vencimiento_2 == date(2027, 1, 5)
    assert lec.monto_2 == Decimal("104000.00")
    assert lec.identificadores == ["M1 L2", "LOS ALAMOS"] and "000123" in lec.notas


def test_cedulon_pdf():
    [lec] = lm.leer_cedulon("Expensas Edificio PRUEBA - Período Diciembre 2026", "Se adjunta", CEDULON)
    assert lec.periodo == "2026-12" and lec.vencimiento == date(2027, 1, 10)
    assert (lec.monto, lec.monto_2) == (Decimal("50000.00"), Decimal("53000.00"))
    assert "1234/5" in lec.identificadores and lec.usa_pdf
    assert lm.leer_cedulon("x", "sin pdf", None) == []


def test_remitentes():
    assert lm.proveedor_de("adm.ejemplo@gmail.com") is None
    assert lm.proveedor_de("Adm <adm.ejemplo@gmail.com>", ["adm.ejemplo@gmail.com"]) == "cedulon"
    assert lm.proveedor_de("avisos@bbva.com.ar") == "bbva"
    assert lm.proveedor_de("alguien@example.com") is None
    # "vence hoy" de Ecogas no trae monto: no se carga nada
    assert lm.leer("avisos@avisos.ecogas.com.ar", "tu factura de gas vence hoy", "Pagala hoy")[1] == []


# ---------- carga en la base ----------

@pytest.fixture
def entorno(tmp_path):
    s = Settings(data_dir=tmp_path, notify_service="notify.mobile_app_prueba")
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    app = crear_app(s, iniciar_tareas=False)
    client = TestClient(app, client=("172.30.32.2", 50000), follow_redirects=False)
    client.get("/", headers=ANA)  # crea a Ana y su reparto "Solo Ana"
    db = make_session_factory(f"sqlite:///{s.db_path}")()
    rep = db.query(Reparto).one().id
    db.add_all([
        Cuenta(proveedor="Ecogas", numero="11112222", reparto_id=rep),
        Cuenta(proveedor="Ecogas", numero="99998888", reparto_id=rep),
        Cuenta(proveedor="EPEC", alias="depto", reparto_id=rep),
        Cuenta(proveedor="Expensas lote", tipo="expensas", numero="M1 L2", reparto_id=rep),
        Cuenta(proveedor="Expensas depto", tipo="expensas", numero="1234/5", reparto_id=rep),
        Cuenta(proveedor="Visa Galicia", tipo="tarjeta", reparto_id=rep),
    ])
    cfg = CorreoConfig(usuario_id="u-ana", usuario="ana@example.com", password="x", destinatario_naranja="",
                       remitentes_cedulon="adm.ejemplo@gmail.com")
    db.add(cfg)
    db.commit()
    yield s, client, db, cfg
    db.close()


def test_lectura_completa(entorno):
    s, client, db, cfg = entorno
    mails = [
        mensaje("factura_digital@ecogas.com.ar", "ECOGAS - Factura Digital - Vencimiento: 15/12/2026", ECOGAS_HTML),
        mensaje("avisos@oficinaepec.com.ar", "EPEC informa vencimiento de documento", EPEC_AVISO),
        mensaje("noreply@consorcioabierto.com", "Expensas Diciembre - LOS ALAMOS", CONSORCIO, html=False),
        mensaje("e-resumen@mensajesgalicia.com.ar", "Tu resumen", GALICIA, html=False),
        mensaje("avisos@novedades.naranjax.com", "Tu resumen vence el 10/ENE/2027",
                "Tu total a pagar es de: $ 1.000,00 Tu resumen vence el 10/ENE/2027", html=False),
    ]
    extraidos = [correo.extraer(m) for m in mails]
    # El cedulón llega como PDF: el texto lo saca pdfplumber; acá se simula
    ced = correo.extraer(mensaje("adm.ejemplo@gmail.com", "Expensas Edificio PRUEBA", "Se adjunta", html=False,
                                 pdf=b"%PDF-1.4 falso"))
    ced.pdf_texto = CEDULON
    extraidos.append(ced)

    def buscar(_cfg, desde, ya):
        assert desde == date(2026, 10, 17)  # 45 días
        return iter([m for m in extraidos if m.message_id not in ya])

    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=buscar)
    assert res == {"leidos": 6, "facturas": 5, "pagos": 0, "sin_cuenta": 0}
    facturas = {f.cuenta.proveedor: f for f in db.query(Factura).all()}
    assert facturas["Ecogas"].cuenta.numero == "11112222" and facturas["Ecogas"].monto == Decimal("12345.67")
    assert facturas["EPEC"].vencimiento == date(2026, 12, 20)
    assert facturas["Expensas lote"].monto_2 == Decimal("104000.00")
    assert facturas["Expensas depto"].archivo.endswith(".pdf")
    assert (s.archivos_dir / facturas["Expensas depto"].archivo).read_bytes() == b"%PDF-1.4 falso"
    assert facturas["Visa Galicia"].id_origen == "tarjeta:6:2027-01-04"
    naranja = db.query(MailLeido).filter(MailLeido.remitente.like("%naranjax%")).one()
    assert naranja.resultado == "ignorado"  # sin destinatario configurado no se lee Naranja

    # Segunda lectura: nada nuevo, nada duplicado
    assert correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=buscar)["leidos"] == 0
    assert db.query(Factura).count() == 5

    # Aviso de pago de EPEC: se anota en la factura pendiente
    pago = correo.extraer(mensaje("avisos@oficinaepec.com.ar", "Epec confirma el pago de tu factura", EPEC_PAGO))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=lambda *a: iter([pago]))
    assert res["pagos"] == 1
    db.refresh(facturas["EPEC"])
    assert facturas["EPEC"].pagada and facturas["EPEC"].pagos[0].medio == "EPEC (aviso de pago)"

    # La página muestra lo leído
    r = client.get("/correo", headers=ANA)
    assert r.status_code == 200 and "Expensas Diciembre - LOS ALAMOS" in r.text


def test_sin_cuenta_se_reintenta(entorno):
    s, _, db, cfg = entorno
    otro = ECOGAS_HTML.replace("11112222", "55556666")
    m = correo.extraer(mensaje("factura_digital@ecogas.com.ar", "ECOGAS - Factura Digital", otro))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=lambda c, d, ya: iter([m] if m.message_id not in ya else []))
    assert res["sin_cuenta"] == 1 and db.query(Factura).count() == 0
    registro = db.query(MailLeido).one()
    assert "55556666" in registro.detalle
    # Ana carga el número en una cuenta y en la próxima lectura entra
    c = db.query(Cuenta).filter_by(numero="99998888").one()
    c.numero = "55556666"
    db.commit()
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=lambda c, d, ya: iter([m] if m.message_id not in ya else []))
    assert res["facturas"] == 1 and db.query(MailLeido).count() == 1


def test_naranja_por_destinatario(entorno):
    s, _, db, cfg = entorno
    db.add(Cuenta(proveedor="Naranja X", tipo="tarjeta", reparto_id=db.query(Reparto).one().id))
    cfg.destinatario_naranja = "ana@otro.example.com"
    db.commit()
    texto = "Tu total a pagar es de: $ 1.000,00 Tu resumen vence el 10/ENE/2027"
    mia = correo.extraer(mensaje("avisos@novedades.naranjax.com", "Resumen", texto, html=False,
                                 para="Ana <ana@otro.example.com>", mid="<n1@x>"))
    ajena = correo.extraer(mensaje("avisos@novedades.naranjax.com", "Resumen", texto.replace("1.000", "2.000"),
                                   html=False, mid="<n2@x>"))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1), buscar=lambda *a: iter([mia, ajena]))
    assert res["facturas"] == 1
    assert db.query(Factura).one().monto == Decimal("1000.00")


class FakeIMAP:
    def __init__(self, host, port, timeout=None):
        self.buscados = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, u, p):
        assert (u, p) == ("ana@example.com", "x")

    def select(self, carpeta, readonly=False):
        assert readonly
        return "OK", [b"3"]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            assert args[1] == "SINCE" and args[2] == "17-Oct-2026"
            return "OK", [b"7" if "ecogas" in args[4] else b""]
        crudo = mensaje("factura_digital@ecogas.com.ar", "ECOGAS - Factura Digital", ECOGAS_HTML,
                        mid="<e1@x>").as_bytes()
        if "HEADER.FIELDS" in args[1]:
            return "OK", [(b"7 (BODY[HEADER.FIELDS (MESSAGE-ID)] {20}", b"Message-ID: <e1@x>\r\n\r\n"), b")"]
        return "OK", [(b"7 (BODY[] {999}", crudo), b")"]


def test_imap(entorno, monkeypatch):
    s, _, db, cfg = entorno
    monkeypatch.setattr(correo.imaplib, "IMAP4_SSL", FakeIMAP)
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1))
    assert res["facturas"] == 1
    assert cfg.ultimo_error == "" and cfg.ultima_lectura is not None
    # Ya leído: ni siquiera se baja el mail completo
    assert correo.leer_casilla(db, s, cfg, date(2026, 12, 1))["leidos"] == 0


def test_error_de_login_queda_registrado(entorno, monkeypatch):
    s, _, db, cfg = entorno

    class Falla(FakeIMAP):
        def login(self, u, p):
            raise correo.imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    monkeypatch.setattr(correo.imaplib, "IMAP4_SSL", Falla)
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 1))
    assert "AUTHENTICATIONFAILED" in res["error"] and "AUTHENTICATIONFAILED" in cfg.ultimo_error


def test_configurar_casilla(entorno):
    _, client, db, _ = entorno
    db.query(CorreoConfig).delete()
    db.commit()
    datos = {"servidor": "imap.gmail.com", "puerto": "993", "usuario": "ana@example.com",
             "password": "abcd efgh ijkl mnop", "carpeta": "INBOX", "dias": "30", "activo": "1"}
    assert client.post("/correo", data=datos, headers=ANA).status_code == 303
    datos["password"] = ""  # vacío: conserva la anterior
    client.post("/correo", data=datos, headers=ANA)
    db.expire_all()
    cfg = db.get(CorreoConfig, "u-ana")
    assert cfg.password == "abcdefghijklmnop" and cfg.dias == 30
    r = client.get("/correo", headers=ANA)
    assert "abcdefghijklmnop" not in r.text  # la contraseña nunca vuelve a la página
