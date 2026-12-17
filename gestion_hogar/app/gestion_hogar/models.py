"""Modelo de datos (SQLite con SQLAlchemy)."""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

Monto = Numeric(14, 2)

TIPOS_CUENTA = ["servicio", "impuesto", "alquiler", "expensas", "tarjeta", "otro"]
FUENTES = ["manual", "mail", "portal"]
INDICES = ["ICL", "IPC", "FIJO"]


class Base(DeclarativeBase):
    pass


class Usuario(Base):
    __tablename__ = "usuario"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # id de usuario de HA
    nombre: Mapped[str] = mapped_column(String(120))
    notify_service: Mapped[str] = mapped_column(String(120), default="")


class Propiedad(Base):
    __tablename__ = "propiedad"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120), unique=True)
    notas: Mapped[str] = mapped_column(Text, default="")


class Reparto(Base):
    """Quién participa de un gasto y en qué porcentaje."""

    __tablename__ = "reparto"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    partes: Mapped[list[RepartoParte]] = relationship(
        back_populates="reparto", cascade="all, delete-orphan", lazy="selectin"
    )

    def porcentaje_de(self, usuario_id: str) -> Decimal:
        for p in self.partes:
            if p.usuario_id == usuario_id:
                return Decimal(p.porcentaje)
        return Decimal(0)

    def incluye(self, usuario_id: str) -> bool:
        return any(p.usuario_id == usuario_id for p in self.partes)


class RepartoParte(Base):
    __tablename__ = "reparto_parte"
    reparto_id: Mapped[int] = mapped_column(ForeignKey("reparto.id"), primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    porcentaje: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    reparto: Mapped[Reparto] = relationship(back_populates="partes")
    usuario: Mapped[Usuario] = relationship(lazy="selectin")


class Cuenta(Base):
    """Una cuenta de un proveedor: un servicio, un impuesto, un alquiler, una tarjeta…"""

    __tablename__ = "cuenta"
    id: Mapped[int] = mapped_column(primary_key=True)
    proveedor: Mapped[str] = mapped_column(String(120))
    tipo: Mapped[str] = mapped_column(String(20), default="servicio")
    propiedad_id: Mapped[int | None] = mapped_column(ForeignKey("propiedad.id"), nullable=True)
    numero: Mapped[str] = mapped_column(String(60), default="")
    alias: Mapped[str] = mapped_column(String(120), default="")
    reparto_id: Mapped[int] = mapped_column(ForeignKey("reparto.id"))
    fuente: Mapped[str] = mapped_column(String(20), default="manual")
    activa: Mapped[bool] = mapped_column(Boolean, default=True)

    propiedad: Mapped[Propiedad | None] = relationship(lazy="selectin")
    reparto: Mapped[Reparto] = relationship(lazy="selectin")

    @property
    def nombre(self) -> str:
        partes = [self.proveedor]
        if self.propiedad:
            partes.append(self.propiedad.nombre)
        if self.alias:
            partes.append(self.alias)
        return " · ".join(partes)


class Factura(Base):
    """Algo a pagar con vencimiento: factura, cuota, expensa, alquiler del mes."""

    __tablename__ = "factura"
    __table_args__ = (UniqueConstraint("id_origen", name="uq_factura_origen"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    cuenta_id: Mapped[int] = mapped_column(ForeignKey("cuenta.id"))
    periodo: Mapped[str] = mapped_column(String(7))  # AAAA-MM
    vencimiento: Mapped[date] = mapped_column(Date)
    monto: Mapped[Decimal] = mapped_column(Monto)
    vencimiento_2: Mapped[date | None] = mapped_column(Date, nullable=True)
    monto_2: Mapped[Decimal | None] = mapped_column(Monto, nullable=True)
    archivo: Mapped[str] = mapped_column(String(255), default="")
    origen: Mapped[str] = mapped_column(String(20), default="manual")
    id_origen: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notas: Mapped[str] = mapped_column(Text, default="")
    creada: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))

    cuenta: Mapped[Cuenta] = relationship(lazy="selectin")
    pagos: Mapped[list[Pago]] = relationship(
        back_populates="factura", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def pagado(self) -> Decimal:
        return sum((Decimal(p.monto) for p in self.pagos), Decimal(0))

    @property
    def pagada(self) -> bool:
        return bool(self.pagos) and self.pagado >= Decimal(self.monto)

    def estado(self, hoy: date) -> str:
        if self.pagada:
            return "pagada"
        if self.vencimiento < hoy and (self.vencimiento_2 is None or self.vencimiento_2 < hoy):
            return "vencida"
        return "pendiente"

    def monto_vigente(self, hoy: date) -> Decimal:
        """Monto a pagar hoy: si pasó el 1.º vencimiento y hay 2.º, el del 2.º."""
        if self.vencimiento_2 and self.monto_2 is not None and hoy > self.vencimiento:
            return Decimal(self.monto_2)
        return Decimal(self.monto)

    def proximo_vencimiento(self, hoy: date) -> date:
        if self.vencimiento_2 and hoy > self.vencimiento:
            return self.vencimiento_2
        return self.vencimiento


class Pago(Base):
    __tablename__ = "pago"
    id: Mapped[int] = mapped_column(primary_key=True)
    factura_id: Mapped[int] = mapped_column(ForeignKey("factura.id"))
    fecha: Mapped[date] = mapped_column(Date)
    monto: Mapped[Decimal] = mapped_column(Monto)
    medio: Mapped[str] = mapped_column(String(60), default="")
    comprobante: Mapped[str] = mapped_column(String(255), default="")
    usuario_id: Mapped[str | None] = mapped_column(ForeignKey("usuario.id"), nullable=True)
    factura: Mapped[Factura] = relationship(back_populates="pagos")


class GastoFijo(Base):
    """Gasto que se repite todos los meses con el mismo monto (expensas fijas, cochera, cuotas)."""

    __tablename__ = "gasto_fijo"
    id: Mapped[int] = mapped_column(primary_key=True)
    cuenta_id: Mapped[int] = mapped_column(ForeignKey("cuenta.id"))
    monto: Mapped[Decimal] = mapped_column(Monto)
    dia_vencimiento: Mapped[int] = mapped_column(default=10)
    desde: Mapped[date] = mapped_column(Date)
    hasta: Mapped[date | None] = mapped_column(Date, nullable=True)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    cuenta: Mapped[Cuenta] = relationship(lazy="selectin")


class Contrato(Base):
    """Contrato de alquiler con actualización por índice."""

    __tablename__ = "contrato"
    id: Mapped[int] = mapped_column(primary_key=True)
    cuenta_id: Mapped[int] = mapped_column(ForeignKey("cuenta.id"))
    fecha_inicio: Mapped[date] = mapped_column(Date)
    duracion_meses: Mapped[int] = mapped_column(default=36)
    monto_inicial: Mapped[Decimal] = mapped_column(Monto)
    indice: Mapped[str] = mapped_column(String(10), default="ICL")
    meses_actualizacion: Mapped[int] = mapped_column(default=12)
    # IPC: cuántos meses antes del mes de actualización termina el período que se mide
    rezago_ipc: Mapped[int] = mapped_column(default=1)
    dia_vencimiento: Mapped[int] = mapped_column(default=10)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    cuenta: Mapped[Cuenta] = relationship(lazy="selectin")


class IndiceValor(Base):
    __tablename__ = "indice_valor"
    indice: Mapped[str] = mapped_column(String(10), primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, primary_key=True)
    valor: Mapped[Decimal] = mapped_column(Numeric(18, 6))


class AvisoEnviado(Base):
    __tablename__ = "aviso_enviado"
    factura_id: Mapped[int] = mapped_column(ForeignKey("factura.id"), primary_key=True)
    clave: Mapped[str] = mapped_column(String(40), primary_key=True)  # ej. "5d" o "vence-hoy"
    enviado: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))


class CorreoConfig(Base):
    """Casilla de mail (IMAP) de un usuario, para leer facturas que llegan por mail."""

    __tablename__ = "correo_config"
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    servidor: Mapped[str] = mapped_column(String(120), default="imap.gmail.com")
    puerto: Mapped[int] = mapped_column(default=993)
    usuario: Mapped[str] = mapped_column(String(200), default="")
    # Contraseña de aplicación. Queda en la base de /data, que solo ve el add-on (y los backups de HA).
    password: Mapped[str] = mapped_column(String(200), default="")
    carpeta: Mapped[str] = mapped_column(String(120), default="INBOX")
    dias: Mapped[int] = mapped_column(default=45)
    # Naranja X: solo se leen los resúmenes dirigidos a esta dirección (a la casilla pueden llegar de otra titular)
    destinatario_naranja: Mapped[str] = mapped_column(String(200), default="")
    # Direcciones que mandan el cedulón de expensas en PDF, separadas por coma
    remitentes_cedulon: Mapped[str] = mapped_column(String(500), default="")
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    ultima_lectura: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ultimo_error: Mapped[str] = mapped_column(Text, default="")

    @property
    def direccion_comprobantes(self) -> str:
        """Tu dirección con +hogar (usuario+hogar@dominio): lo que llega ahí se toma como comprobante de pago."""
        local, _, dominio = (self.usuario or "").strip().lower().partition("@")
        return f"{local.split('+')[0]}+hogar@{dominio}" if local and dominio else ""

    @property
    def direccion_propia(self) -> str:
        local, _, dominio = (self.usuario or "").strip().lower().partition("@")
        return f"{local.split('+')[0]}@{dominio}" if local and dominio else ""

    def es_comprobante(self, remitente: str, destinatarios: list[str]) -> bool:
        """Va a +hogar, o es un mail que te mandaste a vos mismo a otra dirección con + (por ejemplo +home)."""
        if self.direccion_comprobantes and self.direccion_comprobantes in destinatarios:
            return True
        propia = self.direccion_propia
        if not propia or remitente.lower() != propia:
            return False
        local, _, dominio = propia.partition("@")
        return any(d.startswith(f"{local}+") and d.endswith(f"@{dominio}") for d in destinatarios)

    @property
    def cedulones(self) -> list[str]:
        return [x.strip().lower() for x in (self.remitentes_cedulon or "").split(",") if x.strip()]


class MailLeido(Base):
    """Cada mail reconocido que se leyó, con lo que se hizo. Evita cargar dos veces la misma factura."""

    __tablename__ = "mail_leido"
    __table_args__ = (UniqueConstraint("usuario_id", "message_id", name="uq_mail_leido"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    message_id: Mapped[str] = mapped_column(String(300))
    fecha: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remitente: Mapped[str] = mapped_column(String(200), default="")
    asunto: Mapped[str] = mapped_column(String(300), default="")
    # factura | pago | repetido | sin_cuenta | sin_factura | ignorado | error
    resultado: Mapped[str] = mapped_column(String(20))
    detalle: Mapped[str] = mapped_column(Text, default="")
    factura_id: Mapped[int | None] = mapped_column(ForeignKey("factura.id"), nullable=True)
    leido: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))


class ComprobantePendiente(Base):
    """Comprobante de pago que llegó (por mail o subido) y todavía no se asignó a una factura."""

    __tablename__ = "comprobante_pendiente"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    archivo: Mapped[str] = mapped_column(String(255), default="")
    asunto: Mapped[str] = mapped_column(String(300), default="")
    fecha: Mapped[date | None] = mapped_column(Date, nullable=True)
    texto: Mapped[str] = mapped_column(Text, default="")
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))


# ---------- finanzas personales (cada fila es de un usuario y solo la ve él) ----------


class ReciboSueldo(Base):
    __tablename__ = "recibo_sueldo"
    __table_args__ = (UniqueConstraint("usuario_id", "periodo", "tipo", name="uq_recibo_periodo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    periodo: Mapped[str] = mapped_column(String(7))  # AAAA-MM
    tipo: Mapped[str] = mapped_column(String(10), default="mensual")  # mensual | sac
    fecha_pago: Mapped[date | None] = mapped_column(Date, nullable=True)
    haberes: Mapped[Decimal] = mapped_column(Monto)
    aportes: Mapped[Decimal] = mapped_column(Monto)
    ganancias: Mapped[Decimal] = mapped_column(Monto)
    otros_descuentos: Mapped[Decimal] = mapped_column(Monto)
    neto: Mapped[Decimal] = mapped_column(Monto)
    archivo: Mapped[str] = mapped_column(String(255), default="")
    creado: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))
    conceptos: Mapped[list[ReciboConcepto]] = relationship(
        back_populates="recibo", cascade="all, delete-orphan", lazy="selectin", order_by="ReciboConcepto.id"
    )

    @property
    def fecha_referencia(self) -> date:
        """Fecha para gráficos: la de pago, o el día 1 del mes siguiente al período."""
        if self.fecha_pago:
            return self.fecha_pago
        y, m = int(self.periodo[:4]), int(self.periodo[5:7])
        return date(y + (m == 12), m % 12 + 1, 1)


class ReciboConcepto(Base):
    __tablename__ = "recibo_concepto"
    id: Mapped[int] = mapped_column(primary_key=True)
    recibo_id: Mapped[int] = mapped_column(ForeignKey("recibo_sueldo.id"))
    codigo: Mapped[str] = mapped_column(String(8))
    descripcion: Mapped[str] = mapped_column(String(120))
    clase: Mapped[str] = mapped_column(String(12))  # haber | aporte | ganancias | descuento
    cantidad: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    base: Mapped[Decimal | None] = mapped_column(Monto, nullable=True)
    monto: Mapped[Decimal] = mapped_column(Monto)
    recibo: Mapped[ReciboSueldo] = relationship(back_populates="conceptos")


class GananciasConfig(Base):
    """Datos para estimar Ganancias de un usuario en un año."""

    __tablename__ = "ganancias_config"
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    anio: Mapped[int] = mapped_column(primary_key=True)
    conyuge: Mapped[bool] = mapped_column(Boolean, default=False)
    hijos: Mapped[int] = mapped_column(default=0)
    codigos_exentos: Mapped[str] = mapped_column(String(255), default="")  # códigos separados por coma

    @property
    def exentos(self) -> set[str]:
        return {c.strip().upper() for c in self.codigos_exentos.split(",") if c.strip()}


class DeduccionGanancias(Base):
    __tablename__ = "deduccion_ganancias"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    anio: Mapped[int] = mapped_column()
    rubro: Mapped[str] = mapped_column(String(20))
    monto: Mapped[Decimal] = mapped_column(Monto)  # gasto anual (antes de porcentajes y topes)
    notas: Mapped[str] = mapped_column(String(200), default="")


class OperacionInversion(Base):
    """Compra, venta o ajuste de un activo (acción, CEDEAR, bono, FCI…) registrado por el usuario.

    El ticker es siempre el de la especie en pesos (GGAL, AAPL, AL30); la moneda es con qué se pagó o cobró.
    """

    __tablename__ = "inversion_operacion"
    __table_args__ = (UniqueConstraint("usuario_id", "id_origen", name="uq_inversion_origen"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date)
    tipo: Mapped[str] = mapped_column(String(10))  # compra | venta | ajuste (split, dividendo en acciones, canje)
    ticker: Mapped[str] = mapped_column(String(20))
    clase: Mapped[str] = mapped_column(String(10), default="accion")  # accion | cedear | bono | fci | otro
    moneda: Mapped[str] = mapped_column(String(3), default="ARS")  # ARS | USD
    cantidad: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    precio: Mapped[Decimal] = mapped_column(Numeric(18, 6))  # bonos: precio cada 100 nominales
    comision: Mapped[Decimal] = mapped_column(Monto, default=Decimal(0))  # comisión + derechos + IVA
    # Pesos por dólar (MEP) del día; vacío = se toma de la serie USD_MEP
    tipo_cambio: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    id_origen: Mapped[str | None] = mapped_column(String(40), nullable=True)  # p. ej. "iol:196727293"
    notas: Mapped[str] = mapped_column(String(200), default="")
    creado: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))


class PrecioActivo(Base):
    """Último precio conocido de un activo (de mercado o cargado a mano). Es público, no es de un usuario."""

    __tablename__ = "inversion_precio"
    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    moneda: Mapped[str] = mapped_column(String(3), primary_key=True)
    precio: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    fecha: Mapped[datetime] = mapped_column(DateTime)
    fuente: Mapped[str] = mapped_column(String(20), default="manual")  # manual | data912


# ---------- 0.10.0: avisos, vencimientos que no son plata, presupuesto, calendario ----------

CATEGORIAS_VENCIMIENTO = {
    "vtv": "VTV",
    "seguro": "Seguro",
    "licencia": "Licencia o documento",
    "garantia": "Garantía",
    "matafuego": "Matafuego",
    "otro": "Otro",
}


class AvisoUsuario(Base):
    """Aviso ya mandado a un usuario que no depende de una factura (resumen del mes, vencimientos…)."""

    __tablename__ = "aviso_usuario"
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    clave: Mapped[str] = mapped_column(String(80), primary_key=True)
    enviado: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None))


class Vencimiento(Base):
    """Algo que vence y no es una factura: VTV, seguro, licencia, garantía, matafuego."""

    __tablename__ = "vencimiento"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), index=True)
    titulo: Mapped[str] = mapped_column(String(160))
    categoria: Mapped[str] = mapped_column(String(20), default="otro")
    propiedad_id: Mapped[int | None] = mapped_column(ForeignKey("propiedad.id"), nullable=True)
    fecha: Mapped[date] = mapped_column(Date)
    repetir_meses: Mapped[int] = mapped_column(default=0)  # 0 = no se repite
    dias_aviso: Mapped[int] = mapped_column(default=15)
    archivo: Mapped[str] = mapped_column(String(255), default="")
    notas: Mapped[str] = mapped_column(Text, default="")
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    propiedad: Mapped[Propiedad | None] = relationship(lazy="selectin")


class Presupuesto(Base):
    """Cuánto piensa gastar un usuario por mes (su parte) en una propiedad. propiedad_id 0 = sin propiedad."""

    __tablename__ = "presupuesto"
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    propiedad_id: Mapped[int] = mapped_column(primary_key=True)
    monto: Mapped[Decimal] = mapped_column(Monto)


class CalendarioToken(Base):
    """Clave secreta del calendario de vencimientos (ICS) de un usuario."""

    __tablename__ = "calendario_token"
    usuario_id: Mapped[str] = mapped_column(ForeignKey("usuario.id"), primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)


def make_session_factory(db_url: str) -> sessionmaker[Session]:
    engine = create_engine(db_url, connect_args={"check_same_thread": False})

    if db_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - configuración de SQLite
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def facturas_visibles(usuario_id: str):
    """Select de facturas cuyo reparto incluye al usuario."""
    return (
        select(Factura)
        .join(Cuenta, Factura.cuenta_id == Cuenta.id)
        .join(RepartoParte, RepartoParte.reparto_id == Cuenta.reparto_id)
        .where(RepartoParte.usuario_id == usuario_id)
    )


def cuentas_visibles(usuario_id: str):
    return (
        select(Cuenta)
        .join(RepartoParte, RepartoParte.reparto_id == Cuenta.reparto_id)
        .where(RepartoParte.usuario_id == usuario_id)
    )
