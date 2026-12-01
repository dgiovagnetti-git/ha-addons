"""Selector de años: qué años mirar en gráficos y listas (uno o varios, por defecto el actual)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class OpcionAnio:
    anio: int | None  # None = "Todos"
    elegido: bool
    valor: str  # lo que va en ?anios= al tocarlo


@dataclass
class Anios:
    disponibles: list[int]  # del más nuevo al más viejo
    elegidos: list[int]  # del más nuevo al más viejo
    todos: bool

    def incluye(self, anio: int) -> bool:
        return anio in self.elegidos

    @property
    def texto(self) -> str:
        """'2026', '2026 y 2025', '2026, 2025 y 2024'."""
        if self.todos and len(self.elegidos) > 3:
            return "todos los años"
        e = [str(a) for a in self.elegidos]
        return e[0] if len(e) == 1 else ", ".join(e[:-1]) + " y " + e[-1]

    @property
    def opciones(self) -> list[OpcionAnio]:
        ops = []
        for a in self.disponibles:
            if self.todos:
                valor = str(a)
            elif a in self.elegidos:
                resto = [x for x in self.elegidos if x != a]
                valor = ",".join(map(str, resto)) if resto else str(a)
            else:
                valor = ",".join(map(str, sorted(self.elegidos + [a], reverse=True)))
            ops.append(OpcionAnio(a, a in self.elegidos and not self.todos, valor))
        if len(self.disponibles) > 1:
            ops.append(OpcionAnio(None, self.todos, "todos"))
        return ops


def elegir_anios(param: str | None, disponibles: set[int] | list[int], actual: int) -> Anios:
    """param: '2026,2025' o 'todos'. Sin param: el año actual."""
    disp = sorted(set(disponibles) | {actual}, reverse=True)
    if param and param.strip().lower() == "todos":
        return Anios(disp, disp, True)
    elegidos: list[int] = []
    for parte in (param or "").split(","):
        parte = parte.strip()
        if parte.isdigit() and int(parte) in disp and int(parte) not in elegidos:
            elegidos.append(int(parte))
    if not elegidos:
        elegidos = [actual]
    return Anios(disp, sorted(elegidos, reverse=True), len(elegidos) == len(disp) and len(disp) > 1)
