"""Lectura de facturas por mail. Todos los datos son inventados."""
from __future__ import annotations

from datetime import date, datetime, timedelta, UTC
from decimal import Decimal
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from gestion_hogar import correo, lectores_mail as lm
from gestion_hogar.config import Settings
from gestion_hogar.main import crear_app
from gestion_hogar.models import (ComprobantePendiente, CorreoConfig, Cuenta, Factura, MailLeido, Pago, Reparto,
                                  make_session_factory)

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


CONSORCIO_HTML = """<td>Hola Juan</td><td>La administración X informa que están disponibles las expensas del consorcio
<b>LOS ALAMOS</b> y ya
      podés acceder al cupón de pago de tu unidad <b>M1 L2</b>, correspondiente a <b>Diciembre 2026</b>.
  <br/><br/>
  <b><a href="https://app.consorcioabierto.com/pagos/cupon-expensa/abc/pdf">
      Cupón de pago N° 123
    </a></b><br/>
      1º vencimiento (<b>16/12</b>):
    <b>$100.000,00</b><br/>
      2º vencimiento (<b>05/01</b>):
    <b>$104.000,00</b><br/></td>"""


def test_consorcio_desde_html():
    # Así llega de verdad: con versión HTML, que es la que se lee, y fecha y monto en negrita
    mail = correo.extraer(mensaje("ConsorcioAbierto <noreply@consorcioabierto.com>",
                                  "Expensas Diciembre - LOS ALAMOS", CONSORCIO_HTML))
    prov, [lec] = lm.leer(mail.remitente, mail.asunto, mail.texto)
    assert prov == "consorcioabierto"
    assert (lec.monto, lec.vencimiento, lec.monto_2) == (Decimal("100000.00"), date(2026, 12, 16), Decimal("104000.00"))
    assert lec.identificadores == ["M1 L2", "LOS ALAMOS"] and lec.notas == "Cupón N° 123"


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
    assert res == {"leidos": 6, "facturas": 5, "pagos": 0, "comprobantes": 0, "sin_cuenta": 0}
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


# ---------- comprobantes de pago ----------

# Texto como lo devuelve el OCR de un comprobante de Mercado Pago (datos inventados)
COMPROBANTE_OCR = """mercado
pago
Comprobante de pago
28/noviembre/2026 a las 10:15.
$ 12.345**
Ecogas Centro
N.? de operación de Mercado Pago
111222333444
Número de cuenta
11112222
Vencimiento
15/dic/2026
Medio de pago
Dinero disponible
COMPROBANTE DE PAGO DE
M04 ECOGAS CENTRO
99887766 $$$$$$$$12345,67
"""


def test_leer_texto_comprobante():
    from gestion_hogar import comprobantes as cp
    d = cp.leer_texto(COMPROBANTE_OCR)
    assert Decimal("12345.67") in d.montos and "11112222" in d.numeros
    assert date(2026, 12, 15) in d.fechas and d.fechas[0] == date(2026, 11, 28)
    assert d.mercado_pago


def _factura(db, proveedor, monto, venc, numero=None):
    c = db.query(Cuenta).filter_by(proveedor=proveedor, **({"numero": numero} if numero else {})).first()
    f = Factura(cuenta_id=c.id, periodo=f"{venc:%Y-%m}", vencimiento=venc, monto=Decimal(monto))
    db.add(f)
    db.commit()
    return f


def test_comprobante_por_mail_con_imagen(entorno, monkeypatch):
    s, client, db, cfg = entorno
    from gestion_hogar import comprobantes as cp
    monkeypatch.setattr(cp, "ocr", lambda datos, ext=".png": COMPROBANTE_OCR)
    hoy = date.today()
    f1 = _factura(db, "Ecogas", "12345.67", hoy, numero="11112222")
    _factura(db, "Ecogas", "12345.67", hoy, numero="99998888")  # mismo monto, otra cuenta: decide el número
    m = mensaje("ana@example.com", "comprobante.png", "", html=False, para="ana+hogar@example.com")
    m.add_attachment(b"\x89PNG falso", maintype="image", subtype="png", filename="comprobante.png")
    mail = correo.extraer(m)
    assert mail.adjuntos == [(".png", b"\x89PNG falso")]
    res = correo.leer_casilla(db, s, cfg, hoy, buscar=lambda *a: iter([mail]))
    assert res["pagos"] == 1
    db.refresh(f1)
    pago = f1.pagos[0]
    assert f1.pagada and pago.medio.startswith("Mercado Pago") and pago.fecha == date(2026, 11, 28)
    assert (s.archivos_dir / pago.comprobante).read_bytes() == b"\x89PNG falso"


def test_comprobante_sin_factura_queda_para_asignar(entorno, monkeypatch):
    s, client, db, cfg = entorno
    from gestion_hogar import comprobantes as cp
    from gestion_hogar.models import ComprobantePendiente
    monkeypatch.setattr(cp, "ocr", lambda datos, ext=".png": "Comprobante de pago\n$$$$777,00")
    hoy = date.today()
    f = _factura(db, "EPEC", "800.00", hoy)
    r = client.post("/correo/comprobante", files={"archivo": ("pago.jpg", b"jpg", "image/jpeg")}, headers=ANA)
    assert r.status_code == 200 and "Ninguna factura pendiente tiene ese monto" in r.text
    c = db.query(ComprobantePendiente).one()
    assert client.get(f"/correo/comprobante/{c.id}/archivo", headers=ANA).content == b"jpg"
    r = client.post(f"/correo/comprobante/{c.id}/asignar", data={"factura_id": f.id}, headers=ANA)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Factura, f.id).pagada and db.query(ComprobantePendiente).count() == 0


def test_comprobante_subido_se_asigna_solo(entorno, monkeypatch):
    s, client, db, cfg = entorno
    from gestion_hogar import comprobantes as cp
    monkeypatch.setattr(cp, "ocr", lambda datos, ext=".png": COMPROBANTE_OCR)
    f = _factura(db, "Ecogas", "12345.67", date.today(), numero="11112222")
    r = client.post("/correo/comprobante", files={"archivo": ("c.png", b"png", "image/png")}, headers=ANA)
    assert "asignado a Ecogas" in r.text
    db.expire_all()
    assert db.get(Factura, f.id).pagada


# Formatos vistos en 2026-12 al compartir desde Mercado Pago / Mercado Libre (datos inventados)
COMPROBANTE_PDF_MP = """Comprobante de pago
Viernes, 4 de diciembre de 2026, 13:45 hs.
$ 10.16000
Origen y destino
juan perez
CUIT: 20111111112
Mercado Pago
RENTAS CORDOBA
CUIT: 30999999990
N.° de operación de Mercado Pago
555000111222
"""

COMPROBANTE_MUNI_OCR = """mercado
pago
Comprobante de pago
4/diciembre/2026 a las 14:01.
$ 19.220
Municipalidad de Córdoba
N.? de operación de Mercado Pago
555000333444
Número de transacción
149400000000001
Designacion catastral municipal
011122233300004
Vencimiento
10/dic/2026
Persona que pagó
Juan Perez
RAPIPAGO
Fecha: 04/12/2026 Hora: 14:01:07
Empresa: 461 MUNICIPALIDAD DE CORDOBA
Designación catastral: 011122233300004
Periodo a Pagar: 2026/11
PESOS $19,220.00
** TOTAL ** $19,220.00
"""


def test_leer_comprobantes_mercado_pago_nuevos():
    from gestion_hogar import comprobantes as cp
    d = cp.leer_texto(COMPROBANTE_PDF_MP)
    assert d.monto == Decimal("10160.00") and d.montos == {Decimal("10160.00")}  # centavos en superíndice
    assert d.fechas == [date(2026, 12, 4)] and d.operacion == "555000111222" and d.mercado_pago
    d = cp.leer_texto(COMPROBANTE_MUNI_OCR)
    assert d.monto == Decimal("19220") and Decimal("19220") in d.montos and Decimal("192.20") not in d.montos
    assert d.vencimiento == date(2026, 12, 10) and d.periodo == "2026-11" and d.fechas[0] == date(2026, 12, 4)
    assert "11122233300004" in d.numeros
    assert cp.leer_texto("$ 85050").monto == Decimal("850.50")
    assert cp.leer_texto(COMPROBANTE_OCR).monto == Decimal("12345.67")  # "$ 12.345**" + ticket con centavos


def _subir(client, texto, monkeypatch, nombre="c.png"):
    from gestion_hogar import comprobantes as cp
    monkeypatch.setattr(cp, "ocr", lambda datos, ext=".png": texto)
    return client.post("/correo/comprobante", files={"archivo": (nombre, b"png", "image/png")}, headers=ANA)


def test_comprobante_por_numero_de_cuenta_sin_factura_la_crea(entorno, monkeypatch):
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    db.add(Cuenta(proveedor="Muni Córdoba", numero="01-11-222-333-00004", alias="casa", reparto_id=rep))
    db.commit()
    r = _subir(client, COMPROBANTE_MUNI_OCR, monkeypatch)
    assert "factura creada con el comprobante" in r.text
    db.expire_all()
    f = db.query(Factura).one()
    assert f.cuenta.proveedor == "Muni Córdoba" and f.periodo == "2026-11" and f.vencimiento == date(2026, 12, 10)
    assert f.monto == Decimal("19220") and f.pagada and f.pagos[0].fecha == date(2026, 12, 4)
    assert f.pagos[0].medio == "Mercado Pago · op. 555000333444"
    r = _subir(client, COMPROBANTE_MUNI_OCR, monkeypatch)  # el mismo comprobante otra vez
    assert "ya estaba cargado" in r.text
    db.expire_all()
    assert db.query(Factura).count() == 1


def test_comprobante_por_beneficiario_y_asunto(entorno, monkeypatch):
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    db.add_all([Cuenta(proveedor="Aguas Cordobesas", alias="Barros Pasos", reparto_id=rep),
                Cuenta(proveedor="Aguas Cordobesas", alias="9 de Julio", reparto_id=rep)])
    db.commit()
    texto = COMPROBANTE_PDF_MP.replace("RENTAS CORDOBA", "AGUAS CORDOBESAS S A")
    hoy = date.today()
    otra = Factura(cuenta_id=db.query(Cuenta).filter_by(alias="Barros Pasos").one().id, periodo=f"{hoy:%Y-%m}",
                   vencimiento=hoy, monto=Decimal("10160.00"))
    db.add(otra)
    db.commit()
    # Sin decir cuál, va a la única factura pendiente con ese monto
    m = mensaje("ana@example.com", "comprobante.pdf", texto, html=False, para="ana+hogar@example.com")
    res = correo.leer_casilla(db, s, cfg, hoy, buscar=lambda *a: iter([correo.extraer(m)]))
    assert res["pagos"] == 1
    db.refresh(otra)
    assert otra.pagada
    # Con el asunto "Agua 9 de Julio" va a esa cuenta, aunque no tenga la factura cargada
    m = mensaje("ana@example.com", "Agua 9 de Julio", texto.replace("555000111222", "555000111999"), html=False,
                para="ana+hogar@example.com")
    res = correo.leer_casilla(db, s, cfg, hoy, buscar=lambda *a: iter([correo.extraer(m)]))
    assert res["pagos"] == 1
    nueva = db.query(Factura).filter(Factura.id != otra.id).one()
    assert nueva.cuenta.alias == "9 de Julio" and nueva.pagada and nueva.monto == Decimal("10160.00")


def test_comprobante_rentas_por_monto_de_cuotas_anteriores(entorno, monkeypatch):
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    a = Cuenta(proveedor="Rentas Córdoba", alias="casa", reparto_id=rep)
    b = Cuenta(proveedor="Rentas Córdoba", alias="depto", reparto_id=rep)
    db.add_all([a, b])
    db.commit()
    pago_previo = date(2026, 10, 5)  # fija: el comprobante de prueba es del 4/12/2026
    r = _subir(client, COMPROBANTE_PDF_MP, monkeypatch)
    assert "Para asignar" in r.text  # dos cuentas de Rentas y ningún dato para elegir
    # La cuota del mes anterior de "depto" fue del mismo monto: el reintento la reconoce
    previa = Factura(cuenta_id=b.id, periodo="2026-10", vencimiento=pago_previo,
                     monto=Decimal("10160.00"))
    previa.pagos.append(Pago(fecha=pago_previo, monto=Decimal("10160.00")))
    db.add(previa)
    db.commit()
    r = client.post("/correo/comprobantes/reintentar", headers=ANA)
    assert "Comprobantes asignados: 1" in r.text
    db.expire_all()
    nueva = db.query(Factura).filter(Factura.id != previa.id).one()
    assert nueva.cuenta_id == b.id and nueva.pagada and nueva.periodo == "2026-12"
    assert db.query(ComprobantePendiente).count() == 0


def test_asignar_comprobante_a_una_cuenta(entorno, monkeypatch):
    s, client, db, cfg = entorno
    r = _subir(client, "Comprobante de pago\n$ 4.50000", monkeypatch)
    assert "Para asignar" in r.text and "Cuenta (crea la factura)" in r.text
    c = db.query(ComprobantePendiente).one()
    epec = db.query(Cuenta).filter_by(proveedor="EPEC").one()
    r = client.post(f"/correo/comprobante/{c.id}/asignar", data={"destino": f"c:{epec.id}"}, headers=ANA)
    assert r.status_code == 303
    db.expire_all()
    f = db.query(Factura).one()
    assert f.cuenta_id == epec.id and f.monto == Decimal("4500.00") and f.pagada


def test_direccion_comprobantes():
    assert CorreoConfig(usuario="Ana.Perez@gmail.com").direccion_comprobantes == "ana.perez+hogar@gmail.com"
    assert CorreoConfig(usuario="").direccion_comprobantes == ""


@pytest.mark.skipif(not __import__("shutil").which("tesseract"), reason="sin tesseract")
def test_ocr_real():
    from PIL import Image, ImageDraw, ImageFont
    from gestion_hogar import comprobantes as cp
    import io
    img = Image.new("RGB", (900, 300), "white")
    try:
        fuente = ImageFont.load_default(size=40)
    except TypeError:  # Pillow viejo
        fuente = ImageFont.load_default()
    ImageDraw.Draw(img).text((20, 40), "Comprobante de pago\n$$$$12345,67", fill="black", font=fuente)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    texto = cp.ocr(buf.getvalue(), ".png")
    assert Decimal("12345.67") in cp.leer_texto(texto).montos


def test_relee_mail_descartado_antes_del_arreglo(entorno):
    s, client, db, cfg = entorno
    m = correo.extraer(mensaje("noreply@consorcioabierto.com", "Expensas Diciembre - LOS ALAMOS", CONSORCIO_HTML,
                               mid="<consorcio-html@example.com>"))
    db.add(MailLeido(usuario_id="u-ana", message_id=m.message_id, resultado="ignorado", detalle=correo.SIN_DATOS,
                     leido=datetime(2026, 12, 2, 20, 30)))
    db.commit()
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 2), buscar=lambda _c, _d, ya: iter([m] if m.message_id not in ya else []))
    assert res["facturas"] == 1
    assert db.query(MailLeido).filter_by(message_id=m.message_id).one().resultado == "factura"


def test_expensas_en_cuenta_de_tipo_expensas_con_otro_nombre():
    # La cuenta del lote se llama de cualquier forma; alcanza con que sea de tipo expensas y tenga la unidad
    lote = Cuenta(id=1, proveedor="Lote Río Ceballos", tipo="expensas", numero="M1 L2", reparto_id=1, activa=True)
    depto = Cuenta(id=2, proveedor="Brandalessi", tipo="expensas", numero="1234/5", reparto_id=1, activa=True)
    luz = Cuenta(id=3, proveedor="EPEC", tipo="servicio", reparto_id=1, activa=True)
    [lec] = lm.leer_consorcioabierto("Expensas Diciembre - LOS ALAMOS", CONSORCIO)
    assert correo.elegir_cuenta([luz, depto, lote], lec) == (lote, "")


def test_expensas_por_unidad_aunque_la_cuenta_no_sea_de_expensas():
    lote = Cuenta(id=1, proveedor="Exp Lote", tipo="otro", numero="M1 L2", reparto_id=1, activa=True)
    [lec] = lm.leer_consorcioabierto("Expensas Diciembre - LOS ALAMOS", CONSORCIO)
    assert correo.elegir_cuenta([lote], lec) == (lote, "")


def test_consorcio_cargado_tambien_como_remitente_de_cedulon():
    # El usuario agregó ConsorcioAbierto en "remitentes de cedulones": sin PDF, se lee igual con su lector
    prov, [lec] = lm.leer("noreply@consorcioabierto.com", "Expensas Diciembre - LOS ALAMOS", CONSORCIO,
                          cedulones=["noreply@consorcioabierto.com"])
    assert prov == "consorcioabierto" and lec.monto == Decimal("100000.00")


def test_galicia_formato_nuevo():
    texto = ("Ya está listo el resumen de tu Tarjeta de Crédito Visa | | • Vencimiento: 04/12/2026 | | "
             "• Total en pesos: 941.700,66 | | • Total en dólares: 43,28 | | • Pago mínimo: 226.270,00 |")
    prov, [lec] = lm.leer("e-resumen@bancogalicia.com.ar", "Resumen de Tarjeta Visa", texto)
    assert (prov, lec.monto, lec.vencimiento) == ("galicia", Decimal("941700.66"), date(2026, 12, 4))
    assert "43,28" in lec.notas or "43.28" in lec.notas


# EPEC "Factura Digital" (2026-12) reenviada desde Outlook para Android: sin contrato, solo titular y documento.
EPEC_FACTURA_DIGITAL_FW = """<div>Obtener <a href="https://aka.ms/x">Outlook para Android</a></div>
<div id="mail-editor-reference-message-container"><hr>
<div id="divRplyFwdMsg"><strong>De:</strong> EPEC - Factura Digital &lt;avisos@oficinaepec.com.ar&gt;<br>
<strong>Enviado:</strong> viernes, diciembre 11, 2026 10:16:33 a.m.<br>
<strong>Para:</strong> juan@example.com &lt;juan@example.com&gt;<br>
<strong>Asunto:</strong> EPEC - Factura Digital<br></div>
<table><tr><td><p><strong>Hola Juan !</strong></p></td></tr>
<tr><td><p>Te mostramos el detalle de tus facturas:</p></td></tr>
<tr><td><table><tbody>
<tr><td colspan="2">
Titular : <strong>PEREZ JUAN</strong></td><td>
<a href="https://www.epec.com.ar/api/reportes/x">Descargar</a></td></tr>
<tr><td>
Documento</td><td>
Vencimiento</td><td>
Saldo</td></tr>
<tr><td>
<strong>700000001</strong></td><td>
<strong>23/12/26</strong></td><td>
<strong>$ 17663,4</strong></td></tr>
</tbody></table></td></tr></table></div>"""


def test_epec_factura_digital_reenviada():
    mail = correo.extraer(mensaje("Juan <juan@example.com>", "Fw: EPEC - Factura Digital", EPEC_FACTURA_DIGITAL_FW))
    prov, [lec] = lm.leer(mail.remitente, mail.asunto, mail.texto)
    assert prov == "epec" and lec.tipo == "factura"
    assert (lec.monto, lec.vencimiento) == (Decimal("17663.4"), date(2026, 12, 23))
    assert lec.identificadores == ["PEREZ JUAN"] and lec.notas == "Documento 700000001"
    # El mismo mail sin reenviar, y montos con separador de miles
    _, [lec] = lm.leer("avisos@oficinaepec.com.ar", "EPEC - Factura Digital",
                       correo.html_a_texto(EPEC_FACTURA_DIGITAL_FW.replace("17663,4", "17.663,40")))
    assert lec.monto == Decimal("17663.40")


def test_reenvio_gmail_y_mail_desconocido():
    texto = "casa mami\n\n---------- Forwarded message ---------\nFrom: EPEC <avisos@oficinaepec.com.ar>\nDate: x\n"
    assert lm.reenvio(texto) == ("avisos@oficinaepec.com.ar", "casa mami")
    assert lm.reenvio("Hola, nos vemos el sábado") is None
    # Una respuesta que cita a alguien que no es un remitente conocido no se lee
    assert lm.leer("juan@example.com", "Re: hola", "Gracias\nDe: Pedro <pedro@example.com>\nhola") == (None, [])


def test_epec_reenviada_elige_cuenta_por_asunto_o_titular(entorno):
    s, _, db, cfg = entorno
    rep = db.query(Reparto).one().id
    db.add(Cuenta(proveedor="EPEC", alias="mami", numero="0267770000", reparto_id=rep))
    db.commit()
    m = correo.extraer(mensaje("juan@example.com", "Fw: EPEC - Factura Digital", EPEC_FACTURA_DIGITAL_FW))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 15), buscar=lambda c, d, ya: iter([m] if m.message_id not in ya else []))
    # Dos cuentas de EPEC y el mail no trae contrato: queda sin cuenta, explicando qué hacer
    assert res["sin_cuenta"] == 1
    assert "PEREZ JUAN" in db.query(MailLeido).one().detalle
    # Reenviado con el alias en el asunto, entra en esa cuenta
    m2 = correo.extraer(mensaje("juan@example.com", "Fw: EPEC mami", EPEC_FACTURA_DIGITAL_FW, mid="<fw2@x>"))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 15), buscar=lambda c, d, ya: iter([m2]))
    assert res["facturas"] == 1
    f = db.query(Factura).one()
    assert f.cuenta.alias == "mami" and f.monto == Decimal("17663.40") and f.vencimiento == date(2026, 12, 23)
    # Con el titular cargado como n.º de la otra cuenta, el primero (que quedó sin cuenta) entra en ella
    db.query(Cuenta).filter_by(alias="depto").one().numero = "Perez Juan"
    db.commit()
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 15), buscar=lambda c, d, ya: iter([m] if m.message_id not in ya else []))
    assert res["facturas"] == 1
    assert db.query(Factura).filter(Factura.id != f.id).one().cuenta.alias == "depto"


def test_factura_reenviada_a_la_direccion_de_comprobantes(entorno):
    s, _, db, cfg = entorno
    m = correo.extraer(mensaje("ana@example.com", "Fw: EPEC - Factura Digital", EPEC_FACTURA_DIGITAL_FW,
                               para=cfg.direccion_comprobantes))
    [r] = correo.procesar_mail(db, s, cfg, m)
    assert r.resultado == "factura" and db.query(Factura).one().cuenta.alias == "depto"


# Boleta Digital de la Municipalidad de Río Ceballos (2026-12): tabla sin importe. Números inventados.
MUNI_BOLETA = """<p>Sr. Contribuyente, <em><strong>Ud, puede abonar este cedulones en los siguientes canales de pago:
Rapipago, Pago Facil</strong></em></p>
<p>Para acceder a sus boletas haga clic <a href="https://example.com/x">aqu&iacute;&nbsp; </a></p>
<p>Detalle de boletas disponibles: Sr. contribuyente ud puede abonar el presente cedulon</p>
<p><table class="centered-table">
    <tr><td colspan="9" style="text-align: center">Boletas Corrientes</td></tr>
    <tr><td>Tipo de Cuenta</td><td>Cuenta</td><td>Año</td><td>Periodo</td><td>Descripción</td><td>Boleta</td>
        <td>1° Vencimiento</td><td>2° Vencimiento</td><td>3° Vencimiento</td></tr>
<tr >
    <td style="text-align: left">Tasa por Servicio a la Propiedad</td>
    <td style="text-align: left">54321</td>
    <td style="text-align: center">2026</td>
    <td style="text-align: center">012</td>
    <td style="text-align: left"></td>
    <td style="text-align: center">0100000001</td>
    <td style="text-align: center">12/01/2027</td>
    <td style="text-align: center">20/01/2027</td>
    <td style="text-align: center"></td>
</tr>
</table></p>
<p>Para solicitar la baja del servicio de Direcci&oacute;n Fiscal Electr&oacute;nica - Boleta Digital</p>"""
MUNI_REMITENTE = "Municipalidad de Rio Ceballos <rioceballos-noresponder@municipalidad.com.ar>"


def test_municipalidad_boleta_digital():
    m = correo.extraer(mensaje(MUNI_REMITENTE, "CUOTA 12, TASA POR SERVICIO A LA PROPIEDAD", MUNI_BOLETA))
    prov, [lec] = lm.leer(m.remitente, m.asunto, m.texto)
    assert prov == "municipalidad" and lec.tipo == "factura" and lec.monto is None
    assert (lec.vencimiento, lec.vencimiento_2, lec.periodo) == (date(2027, 1, 12), date(2027, 1, 20), "2026-12")
    assert lec.identificadores == ["54321"]
    assert lec.notas == "Tasa por Servicio a la Propiedad · Boleta 0100000001"
    # La misma tabla en HTML crudo dentro del texto plano (así la muestra Gmail)
    _, [lec2] = lm.leer(m.remitente, m.asunto, MUNI_BOLETA)
    assert lec2.vencimiento == lec.vencimiento and lec2.identificadores == ["54321"]
    # El mail de adhesión (sin vencimientos) no carga nada
    adh = "<table><tr><td>Tipo de Cuenta</td><td>Cuenta</td><td>Tipo Doc</td><td>Documento</td></tr>" \
          "<tr><td>Tasa por Servicio a la Propiedad</td><td>54321</td><td>DNI</td><td>20000000</td></tr></table>"
    assert lm.leer(m.remitente, "Adhesión a Boleta Digital", correo.html_a_texto(adh)) == ("municipalidad", [])


def test_municipalidad_carga_con_monto_estimado_y_lo_corrige_al_pagar(entorno):
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    muni_cba = Cuenta(proveedor="Municipalidad de Córdoba", numero="9999", reparto_id=rep)
    # Cargada sin el n.º de cuenta de la muni: se reconoce por el nombre del lugar en el remitente
    lote = Cuenta(proveedor="Muni", alias="Lote Río Ceballos", tipo="impuesto", reparto_id=rep)
    db.add_all([muni_cba, lote])
    db.commit()
    m = correo.extraer(mensaje(MUNI_REMITENTE, "CUOTA 12, TASA POR SERVICIO A LA PROPIEDAD", MUNI_BOLETA))
    res = correo.leer_casilla(db, s, cfg, date(2026, 12, 16), buscar=lambda c, d, ya: iter([m]))
    assert res["facturas"] == 1
    f = db.query(Factura).one()
    assert f.cuenta_id == lote.id and f.monto == Decimal(0) and f.vencimiento == date(2027, 1, 12)
    assert f.monto_2 is None and f.vencimiento_2 == date(2027, 1, 20)
    assert correo.MONTO_ESTIMADO in f.notas and "Boleta 0100000001" in f.notas
    # Al pagarla, el monto pagado pasa a ser el de la factura y se saca el aviso
    r = client.post(f"/facturas/{f.id}/pagar", data={"fecha": "2027-01-10", "monto": "15.000,00", "medio": ""},
                    headers=ANA)
    assert r.status_code in (302, 303)
    db.expire_all()
    f = db.get(Factura, f.id)
    assert f.monto == Decimal("15000.00") and f.pagada and correo.MONTO_ESTIMADO not in f.notas
    assert "Boleta 0100000001" in f.notas

    # La cuota siguiente toma el monto de la anterior; con el n.º de cuenta cargado entra aunque la cuenta se llame
    # distinto ("Lote Río Ceballos" sin "muni")
    lote.proveedor, lote.alias, lote.numero = "Lote", "Río Ceballos", "54321"
    db.commit()
    sig = MUNI_BOLETA.replace(">012<", ">001<").replace(">2026<", ">2027<").replace("12/01/2027", "10/02/2027") \
        .replace("20/01/2027", "20/02/2027")
    m2 = correo.extraer(mensaje(MUNI_REMITENTE, "CUOTA 1, TASA POR SERVICIO A LA PROPIEDAD", sig, mid="<muni2@x>"))
    res = correo.leer_casilla(db, s, cfg, date(2027, 1, 16), buscar=lambda c, d, ya: iter([m2]))
    assert res["facturas"] == 1
    f2 = db.query(Factura).filter(Factura.id != f.id).one()
    assert f2.cuenta_id == lote.id and f2.monto == Decimal("15000.00") and f2.periodo == "2027-01"
    assert "cuota 2026-12" in f2.notas


def test_factura_de_la_muni_se_ve(entorno):
    """La boleta trae 2.º vencimiento pero no su monto: la página de la factura no tiene que fallar."""
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    db.add(Cuenta(proveedor="Muni", alias="Lote Río Ceballos", reparto_id=rep))
    db.commit()
    m = correo.extraer(mensaje(MUNI_REMITENTE, "CUOTA 12, TASA POR SERVICIO A LA PROPIEDAD", MUNI_BOLETA))
    correo.leer_casilla(db, s, cfg, date(2026, 12, 16), buscar=lambda c, d, ya: iter([m]))
    f = db.query(Factura).one()
    assert f.vencimiento_2 is not None and f.monto_2 is None
    r = client.get(f"/facturas/{f.id}", headers=ANA)
    assert r.status_code == 200 and "sin monto" in r.text
    for url in ("/", "/vencimientos", "/mes", f"/cuentas/{f.cuenta_id}"):
        assert client.get(url, headers=ANA).status_code == 200, url


AGUAS = """<html><head><title>FD-MENSUAL-V1</title></head><body><table><tr><td></td></tr>
<tr><td>Estimado Cliente, está disponible su factura digital perÍodo 12/2026</td></tr>
<tr><td><table><tr><td><p>Unidad de Facturación</p></td></tr><tr><td></td></tr><tr><td><p>123456</p></td></tr></table></td>
<td><table><tr><td><p>Cliente</p></td></tr><tr><td><p>PEREZ JUAN<br>CALLE FALSA, JOSE 123<br>CP 5000 CENTRO</p></td></tr>
</table></td></tr>
<tr><td></td><td>Período</td><td>12/2026</td></tr>
<tr><td>Total a Pagar</td><td>$ 23456,78</td></tr>
<tr><td>Vencimiento</td><td>13/01/2027</td></tr>
<tr><td>Factura 0010-12345678</td></tr>
<tr><td>Servicio de Agua No Medido</td><td>$ 20000,00</td></tr>
<tr><td>TOTAL</td><td>$ 23456,78</td></tr></table></body></html>"""
AGUAS_REMITENTE = "Aguas Cordobesas <factura_digital@fd.aguascordobesas.com.ar>"


def test_aguas_cordobesas():
    m = correo.extraer(mensaje(AGUAS_REMITENTE, "Factura Digital período 12/2026", AGUAS))
    prov, [lec] = lm.leer(m.remitente, m.asunto, m.texto)
    assert prov == "aguas" and lec.monto == Decimal("23456.78") and lec.vencimiento == date(2027, 1, 13)
    assert lec.periodo == "2026-12" and lec.identificadores == ["123456"] and lec.notas == "Factura 0010-12345678"
    assert lec.domicilio == "CALLE FALSA, JOSE 123 CP 5000 CENTRO"
    # Las novedades y los avisos del mismo dominio no son facturas
    assert lm.proveedor_de("rrii@aguascordobesas.com.ar") is None


@pytest.mark.parametrize("numero, alias, resultado", [
    ("123456", "Otra", "factura"),  # por la unidad de facturación
    ("", "Calle Falsa", "factura"),  # sin número: por el domicilio
    ("", "Otra", "sin_cuenta"),  # dos cuentas de Aguas y nada que las distinga
])
def test_aguas_elige_la_cuenta(entorno, numero, alias, resultado):
    s, client, db, cfg = entorno
    rep = db.query(Reparto).one().id
    casa = Cuenta(proveedor="Aguas Cordobesas", alias=alias, numero=numero, reparto_id=rep)
    db.add_all([casa, Cuenta(proveedor="Aguas Cordobesas", alias="9 de Julio", reparto_id=rep)])
    db.commit()
    m = correo.extraer(mensaje(AGUAS_REMITENTE, "Factura Digital período 12/2026", AGUAS))
    correo.leer_casilla(db, s, cfg, date(2026, 12, 25), buscar=lambda c, d, ya: iter([m]))
    assert db.query(MailLeido).one().resultado == resultado
    if resultado == "factura":
        f = db.query(Factura).one()
        assert f.cuenta_id == casa.id and f.monto == Decimal("23456.78") and f.periodo == "2026-12"
        assert client.get(f"/facturas/{f.id}", headers=ANA).status_code == 200


def test_comprobante_mandado_a_otra_direccion_con_mas(entorno, monkeypatch):
    """Te mandás el comprobante a +home en vez de +hogar: también se toma como comprobante."""
    s, _, db, cfg = entorno
    from gestion_hogar import comprobantes as cp
    monkeypatch.setattr(cp, "ocr", lambda datos, ext=".png": COMPROBANTE_OCR)
    hoy = date.today()
    f1 = _factura(db, "Ecogas", "12345.67", hoy, numero="11112222")
    m = mensaje("Ana <ana@example.com>", "Ecogas casa", "", html=False, para="ana+home@example.com")
    m.add_attachment(b"\x89PNG falso", maintype="image", subtype="png", filename="comprobante.png")
    res = correo.leer_casilla(db, s, cfg, hoy, buscar=lambda *a: iter([correo.extraer(m)]))
    assert res["pagos"] == 1
    db.refresh(f1)
    assert f1.pagada
    # De otra persona a una dirección con + que no es +hogar: no es un comprobante
    assert not cfg.es_comprobante("otro@example.com", ["ana+home@example.com"])
    assert not cfg.es_comprobante("ana@example.com", ["otra+home@example.com"])
    assert cfg.es_comprobante("otro@example.com", ["ana+hogar@example.com"])
