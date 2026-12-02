"""Configuración: opciones del add-on (/data/options.json) y variables de entorno."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass
class Settings:
    data_dir: Path
    notify_service: str = ""
    dias_aviso: list[int] = field(default_factory=lambda: [5, 1])
    hora_tareas: int = 9
    umbral_aumento: int = 30  # % sobre el promedio (ajustado por IPC) para avisar de una factura que subió de golpe
    supervisor_token: str = ""
    ha_api_url: str = "http://supervisor/core/api"
    tz: ZoneInfo = ZoneInfo("America/Argentina/Cordoba")
    # Solo en desarrollo: usuario fijo cuando no hay encabezados de ingress
    dev_user: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "hogar.db"

    @property
    def archivos_dir(self) -> Path:
        return self.data_dir / "archivos"


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("GH_DATA_DIR", "/data"))
    opts: dict = {}
    options_file = data_dir / "options.json"
    if options_file.exists():
        opts = json.loads(options_file.read_text(encoding="utf-8"))
    tz_name = os.environ.get("TZ") or "America/Argentina/Cordoba"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # zona inválida: se usa la de Córdoba
        tz = ZoneInfo("America/Argentina/Cordoba")
    s = Settings(
        data_dir=data_dir,
        notify_service=opts.get("notify_service", ""),
        dias_aviso=list(opts.get("dias_aviso", [5, 1])),
        hora_tareas=int(opts.get("hora_tareas", 9)),
        umbral_aumento=int(opts.get("umbral_aumento", 30)),
        supervisor_token=os.environ.get("SUPERVISOR_TOKEN", ""),
        tz=tz,
        dev_user=os.environ.get("GH_DEV_USER", ""),
    )
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.archivos_dir.mkdir(parents=True, exist_ok=True)
    return s
