# Add-ons de Home Assistant

| Add-on | Qué hace |
|---|---|
| [Gestión del Hogar](gestion_hogar/) | Facturas, vencimientos, comprobantes y alquileres del hogar |

## Instalación

1. En Home Assistant: Configuración → Complementos → Tienda de complementos → ⋮ → Repositorios.
2. Agregar la URL de este repositorio.
3. Instalar "Gestión del Hogar", revisar la configuración y arrancarlo. Aparece "Hogar" en el panel lateral.

Mientras el repositorio sea privado, HA no lo puede leer sin credenciales. La alternativa es instalarlo como
add-on local: copiar la carpeta `gestion_hogar/` a `/addons/` de la Pi (por ejemplo con Studio Code Server o
Samba), ir a la tienda, ⋮ → "Buscar actualizaciones", y aparece en "Complementos locales".

## Desarrollo

```bash
cd gestion_hogar/app
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
python -m pytest -q
# Correr local, sin HA (usuario fijo de desarrollo):
GH_DATA_DIR=/tmp/hogar GH_DEV_USER=dev uvicorn gestion_hogar.main:crear_app --factory --port 8099
```
