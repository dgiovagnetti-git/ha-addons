"""Gráficos de líneas en SVG, generados en el servidor (sin JavaScript ni librerías externas)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape

# Colores pensados para verse en modo claro y oscuro
COLORES = ["#2f80ed", "#e2711d", "#27ae60", "#9b51e0", "#d64f7a", "#7a8c99"]
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


@dataclass
class Linea:
    nombre: str
    puntos: list[tuple[date, Decimal | float]]
    punteada: bool = False


def _abreviar(v: float) -> str:
    a = abs(v)
    if a < 0.05:
        return "0"
    if a >= 1_000_000:
        return f"{v / 1_000_000:.1f} M".replace(".", ",")
    if a >= 10_000:
        return f"{v / 1_000:.0f} mil"
    if a >= 1_000:
        return f"{v:,.0f}".replace(",", ".")
    return f"{v:.0f}" if a >= 10 else f"{v:.1f}".replace(".", ",")


def por_mes_del_anio(puntos: list[tuple[date, Decimal | float]]) -> list[tuple[date, Decimal | float]]:
    """Lleva los puntos a un mismo año (el 2000) para superponer años distintos mes a mes."""
    return [(date(2000, f.month, 1), v) for f, v in puntos]


def lineas_svg(lineas: list[Linea], alto: int = 260, ancho: int = 720, titulo: str = "",
               solo_meses: bool = False) -> str:
    """solo_meses: el eje muestra meses sin año (para comparar años superpuestos con por_mes_del_anio)."""
    lineas = [ln for ln in lineas if ln.puntos]
    if not lineas:
        return '<p class="muted">Todavía no hay datos para este gráfico.</p>'
    todos = [(f, float(v)) for ln in lineas for f, v in ln.puntos]
    f0 = min(f for f, _ in todos).toordinal()
    f1 = max(f for f, _ in todos).toordinal()
    vmin = min(v for _, v in todos)
    vmax = max(v for _, v in todos)
    if vmin > 0 and vmin < vmax * 0.6:
        vmin = 0.0
    margen = (vmax - vmin) * 0.08 or abs(vmax) * 0.1 or 1
    vmin, vmax = vmin - (margen if vmin != 0 else 0), vmax + margen
    izq, der, arr, aba = 78, 30, 12, 50
    w, h = ancho - izq - der, alto - arr - aba

    def x(f: date) -> float:
        return izq + (w * (f.toordinal() - f0) / (f1 - f0) if f1 > f0 else w / 2)

    def y(v: float) -> float:
        return arr + h - h * (v - vmin) / (vmax - vmin)

    partes = [
        f'<svg viewBox="0 0 {ancho} {alto}" role="img" class="grafico" aria-label="{escape(titulo)}">',
    ]
    for i in range(5):  # grilla horizontal
        v = vmin + (vmax - vmin) * i / 4
        partes.append(f'<line x1="{izq}" x2="{ancho - der}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grilla"/>')
        partes.append(f'<text x="{izq - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{_abreviar(v)}</text>')
    # etiquetas de meses (hasta ~8)
    d0, d1 = date.fromordinal(f0), date.fromordinal(f1)
    meses = []
    a, m = d0.year, d0.month
    while (a, m) <= (d1.year, d1.month):
        meses.append(date(a, m, 1))
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    paso = max(1, len(meses) // 8 + (1 if len(meses) % 8 else 0))
    for fm in meses[::paso]:
        if fm.toordinal() < f0:
            continue
        etiqueta = MESES[fm.month - 1] + (
            f" {fm.year % 100:02d}" if not solo_meses and (fm.month == 1 or fm == meses[0]) else "")
        partes.append(f'<text x="{x(fm):.1f}" y="{alto - aba + 22}" text-anchor="middle">{etiqueta}</text>')
    for i, ln in enumerate(lineas):
        color = COLORES[i % len(COLORES)]
        pts = sorted(ln.puntos)
        d = " ".join(f"{x(f):.1f},{y(float(v)):.1f}" for f, v in pts)
        guion = ' stroke-dasharray="5 4"' if ln.punteada else ""
        partes.append(f'<polyline points="{d}" fill="none" stroke="{color}" class="serie-{i % len(COLORES)}" stroke-width="2.5"{guion}/>')
        if len(pts) <= 40:
            for f, v in pts:
                partes.append(
                    f'<circle cx="{x(f):.1f}" cy="{y(float(v)):.1f}" r="3" fill="{color}" class="serie-{i % len(COLORES)}">'
                    f"<title>{escape(ln.nombre)} {f:%d/%m/%Y}: {_abreviar(float(v))}</title></circle>"
                )
    # leyenda
    lx = izq
    for i, ln in enumerate(lineas):
        color = COLORES[i % len(COLORES)]
        partes.append(f'<rect x="{lx}" y="{alto - 16}" width="14" height="4" fill="{color}" class="serie-{i % len(COLORES)}"/>')
        partes.append(f'<text x="{lx + 16}" y="{alto - 11}">{escape(ln.nombre)}</text>')
        lx += 32 + 10 * len(ln.nombre)
    partes.append("</svg>")
    return "".join(partes)
