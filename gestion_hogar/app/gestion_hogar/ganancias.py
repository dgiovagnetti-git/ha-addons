"""Estimación del impuesto a las ganancias de un empleado en relación de dependencia (4.ª categoría).

Es una estimación para planificar, no la liquidación del empleador. Cálculo anual:

    ganancia bruta (haberes del año, con SAC)
  − aportes (jubilación, Ley 19.032, obra social)
  − deducciones generales (las de SiRADIG, con sus topes)
  − deducciones personales (ganancia no imponible, deducción especial, cargas de familia)
  = ganancia neta sujeta a impuesto → escala del art. 94 → impuesto anual

Tablas: ARCA, régimen de retención, período julio a diciembre 2026, importes acumulados a diciembre
(Deducciones-personales-art-30-jul-dic-2026.pdf y Tabla-Art-94-LIG-per-jul-a-dic-2026.pdf). Cambian cada
semestre: se agregan acá con el año como clave.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

D = Decimal


@dataclass(frozen=True)
class Tabla:
    nombre: str
    ganancia_no_imponible: Decimal
    deduccion_especial: Decimal  # art. 30 inc. c) ap. 2 (relación de dependencia)
    conyuge: Decimal
    hijo: Decimal
    # (desde, monto fijo, alícuota) — cada tramo va desde "desde" hasta el "desde" del siguiente
    escala: tuple[tuple[Decimal, Decimal, Decimal], ...]


TABLAS: dict[int, Tabla] = {
    2026: Tabla(
        nombre="ARCA julio–diciembre 2026, acumulado a diciembre",
        ganancia_no_imponible=D("5585736.93"),
        deduccion_especial=D("26811537.29"),
        conyuge=D("5260643.86"),
        hijo=D("2652961.90"),
        escala=(
            (D("0"), D("0"), D("0.05")),
            (D("2168491.89"), D("108424.59"), D("0.09")),
            (D("4336983.77"), D("303588.86"), D("0.12")),
            (D("6505475.65"), D("563807.89"), D("0.15")),
            (D("9758213.49"), D("1051718.57"), D("0.19")),
            (D("19516426.99"), D("2905779.13"), D("0.23")),
            (D("29274640.48"), D("5150168.23"), D("0.27")),
            (D("43911960.73"), D("9102244.70"), D("0.31")),
            (D("65867941.10"), D("15908598.62"), D("0.35")),
        ),
    ),
}


def tabla_para(anio: int) -> Tabla | None:
    """La tabla del año, o la más nueva anterior (marcada como desactualizada por quien la use)."""
    if anio in TABLAS:
        return TABLAS[anio]
    previas = [a for a in TABLAS if a < anio]
    return TABLAS[max(previas)] if previas else None


def impuesto_escala(tabla: Tabla, neta: Decimal) -> tuple[Decimal, Decimal]:
    """(impuesto, alícuota marginal) para una ganancia neta sujeta a impuesto."""
    if neta <= 0:
        return D(0), D(0)
    desde, fijo, alic = tabla.escala[0]
    for tramo in tabla.escala:
        if neta >= tramo[0]:
            desde, fijo, alic = tramo
    return (fijo + (neta - desde) * alic).quantize(D("0.01")), alic


# ---------- deducciones generales (SiRADIG) ----------

@dataclass(frozen=True)
class Rubro:
    clave: str
    nombre: str
    regla: str  # explicación corta del tope
    porcentaje: Decimal = D(1)  # parte del gasto que se deduce
    tope_gni: bool = False  # tope: ganancia no imponible
    tope_5pct: bool = False  # tope: 5 % de la ganancia neta antes de estas deducciones


RUBROS: dict[str, Rubro] = {r.clave: r for r in [
    Rubro("alquiler", "Alquiler de la vivienda", "40 % de lo pagado, hasta la ganancia no imponible. Solo si sos "
          "locatario del contrato (el garante no deduce).", D("0.40"), tope_gni=True),
    Rubro("domestico", "Servicio doméstico", "Sueldo y aportes pagados, hasta la ganancia no imponible.",
          tope_gni=True),
    Rubro("prepaga", "Prepaga (cuotas médico-asistenciales)", "Hasta el 5 % de la ganancia neta.", tope_5pct=True),
    Rubro("medicos", "Honorarios médicos", "40 % de lo facturado, hasta el 5 % de la ganancia neta.", D("0.40"),
          tope_5pct=True),
    Rubro("donaciones", "Donaciones", "Hasta el 5 % de la ganancia neta.", tope_5pct=True),
    Rubro("seguro_vida", "Seguro de vida y retiro", "Tiene tope anual fijo de ARCA: cargá el monto ya topeado."),
    Rubro("indumentaria", "Indumentaria y equipamiento de trabajo",
          "Solo si el empleador lo exige y no lo reintegra."),
    Rubro("hipotecario", "Intereses de crédito hipotecario", "Tiene tope anual fijo: cargá el monto ya topeado."),
    Rubro("otro", "Otra deducción", "Cargá el monto deducible."),
]}


@dataclass
class DeduccionAplicada:
    rubro: Rubro
    cargado: Decimal
    computable: Decimal

    @property
    def topeado(self) -> bool:
        return self.computable < (self.cargado * self.rubro.porcentaje).quantize(D("0.01"))


def aplicar_deducciones(tabla: Tabla, montos: dict[str, Decimal], neta_previa: Decimal) -> list[DeduccionAplicada]:
    tope5 = max(neta_previa, D(0)) * D("0.05")
    res = []
    for clave, monto in montos.items():
        r = RUBROS.get(clave, RUBROS["otro"])
        c = (monto * r.porcentaje).quantize(D("0.01"))
        if r.tope_gni:
            c = min(c, tabla.ganancia_no_imponible)
        if r.tope_5pct:
            c = min(c, tope5.quantize(D("0.01")))
        res.append(DeduccionAplicada(r, monto, max(c, D(0))))
    return res


# ---------- cálculo ----------

@dataclass
class Estimacion:
    tabla: Tabla
    bruto: Decimal
    aportes: Decimal
    deducciones: list[DeduccionAplicada] = field(default_factory=list)
    conyuge: bool = False
    hijos: int = 0

    @property
    def neta_previa(self) -> Decimal:
        return self.bruto - self.aportes

    @property
    def generales(self) -> Decimal:
        return sum((d.computable for d in self.deducciones), D(0))

    @property
    def personales(self) -> Decimal:
        t = self.tabla
        return (t.ganancia_no_imponible + t.deduccion_especial
                + (t.conyuge if self.conyuge else 0) + t.hijo * self.hijos)

    @property
    def neta_sujeta(self) -> Decimal:
        return max(self.neta_previa - self.generales - self.personales, D(0))

    @property
    def impuesto(self) -> Decimal:
        return impuesto_escala(self.tabla, self.neta_sujeta)[0]

    @property
    def alicuota_marginal(self) -> Decimal:
        return impuesto_escala(self.tabla, self.neta_sujeta)[1]

    def ahorro_por(self, monto_deducible: Decimal) -> Decimal:
        """Cuánto baja el impuesto anual si se deduce este monto más."""
        nueva = max(self.neta_sujeta - monto_deducible, D(0))
        return self.impuesto - impuesto_escala(self.tabla, nueva)[0]


def estimar(tabla: Tabla, bruto: Decimal, aportes: Decimal, montos: dict[str, Decimal] | None = None,
            conyuge: bool = False, hijos: int = 0) -> Estimacion:
    deducciones = aplicar_deducciones(tabla, montos or {}, bruto - aportes)
    return Estimacion(tabla, bruto, aportes, deducciones, conyuge, hijos)


# ---------- proyección del año a partir de los recibos ----------

@dataclass
class Proyeccion:
    meses_reales: list[str]  # períodos con recibo
    meses_estimados: list[str]  # períodos que faltan, estimados
    bruto: Decimal
    aportes: Decimal
    retenido: Decimal  # Ganancias neta de devoluciones, según recibos
    sac2_estimado: bool


def es_ajuste_anio_anterior(c) -> bool:
    d = c.descripcion.lower()
    return c.clase == "ganancias" and "dif" in d and "año" in d


def proyectar_anio(recibos, anio: int, ultimo_mes: int = 12, exentos: set[str] | None = None) -> Proyeccion | None:
    """Suma los recibos del año y estima los meses que faltan repitiendo el último mes "habitual".

    `recibos` son filas con periodo, tipo, haberes, aportes, ganancias y conceptos (de ReciboSueldo).
    El mes habitual descuenta conceptos que no se repiten (vacaciones, bonificaciones, SAC).
    El SAC del 2.º semestre, si no está, se estima con el del 1.º escalado por el sueldo básico.
    `exentos`: códigos de concepto que no pagan Ganancias (se restan del bruto).
    El ajuste de Ganancias del año anterior (ej. "Dif.imp.pago/dev. año a") no cuenta como retenido del año.
    """
    exentos = exentos or set()
    del_anio = [r for r in recibos if int(r.periodo[:4]) == anio]
    if not del_anio:
        return None
    mensuales = sorted((r for r in del_anio if r.tipo == "mensual"), key=lambda r: r.periodo)
    bruto = sum((D(c.monto) for r in del_anio for c in r.conceptos
                 if c.clase == "haber" and c.codigo not in exentos), D(0))
    aportes = sum((D(r.aportes) for r in del_anio), D(0))
    retenido = sum((D(c.monto) for r in del_anio for c in r.conceptos
                    if c.clase == "ganancias" and not es_ajuste_anio_anterior(c)), D(0))
    meses_con = {int(r.periodo[5:7]) for r in mensuales}
    faltan = [m for m in range(1, ultimo_mes + 1) if m not in meses_con]
    if faltan and mensuales:
        ult = mensuales[-1]
        habitual = sum((D(c.monto) for c in ult.conceptos
                        if c.clase == "haber" and not _no_habitual(c) and c.codigo not in exentos), D(0))
        ratio = habitual / D(ult.haberes) if ult.haberes else D(1)
        bruto += habitual * len(faltan)
        aportes += (D(ult.aportes) * ratio).quantize(D("0.01")) * len(faltan)
    sacs = {r.periodo for r in del_anio if r.tipo == "sac"}
    sac2 = f"{anio:04d}-12" in sacs
    if not sac2 and ultimo_mes == 12:
        sac1 = next((r for r in del_anio if r.tipo == "sac"), None)
        if sac1 and mensuales:
            b1 = _basico_semestre(mensuales, 1)
            b2 = _basico_semestre(mensuales, 2) or b1
            factor = (b2 / b1) if b1 else D(1)
            sac1_gravado = sum((D(c.monto) for c in sac1.conceptos
                                if c.clase == "haber" and c.codigo not in exentos), D(0))
            bruto += (sac1_gravado * factor).quantize(D("0.01"))
            aportes += (D(sac1.aportes) * factor).quantize(D("0.01"))
    return Proyeccion(
        meses_reales=[r.periodo for r in mensuales],
        meses_estimados=[f"{anio:04d}-{m:02d}" for m in faltan],
        bruto=bruto, aportes=aportes, retenido=retenido,
        sac2_estimado=not sac2 and ultimo_mes == 12,
    )


def _no_habitual(c) -> bool:
    d = c.descripcion.lower()
    return any(p in d for p in ("vacaciones", "bonificaci", "s.a.c", "sac ", "retroactiv", "premio"))


def _basico_semestre(mensuales, semestre: int) -> Decimal | None:
    meses = range(1, 7) if semestre == 1 else range(7, 13)
    valores = []
    for r in mensuales:
        if int(r.periodo[5:7]) in meses:
            for c in r.conceptos:
                if c.clase == "haber" and (c.codigo == "0100" or c.descripcion.lower().startswith("sueldo")):
                    if c.cantidad and 0 < c.cantidad <= 31:
                        valores.append(D(c.monto) * 30 / D(c.cantidad))
                    break
    return max(valores) if valores else None


def impuesto_a_la_fecha(tabla: Tabla, est: Estimacion, bruto: Decimal, aportes: Decimal, meses: int) -> Decimal:
    """Impuesto que correspondería retener hasta el mes `meses`, prorrateando escala y deducciones anuales.

    Aproxima las tablas acumuladas mensuales de ARCA (que son la escala anual × meses / 12).
    """
    if meses <= 0:
        return D(0)
    f = D(meses) / 12
    escala = tuple((d * f, fijo * f, a) for d, fijo, a in tabla.escala)
    t = Tabla(tabla.nombre, tabla.ganancia_no_imponible, tabla.deduccion_especial, tabla.conyuge, tabla.hijo, escala)
    neta = bruto - aportes - (est.generales + est.personales) * f
    return impuesto_escala(t, max(neta, D(0)))[0]
