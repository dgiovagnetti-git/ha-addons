# Imagen multi-arquitectura (aarch64 para la Raspberry Pi 5, amd64 para pruebas)
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GH_DATA_DIR=/data

# tesseract: OCR para leer los comprobantes de pago que llegan como imagen (Mercado Pago)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-spa \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/gestion_hogar ./gestion_hogar

# Solo escucha en el puerto de ingress; el acceso lo controla el Supervisor de HA.
# Sin --proxy-headers: la app tiene que ver la IP del Supervisor (172.30.32.2), no la del navegador.
EXPOSE 8099
CMD ["uvicorn", "gestion_hogar.main:crear_app", "--factory", "--host", "0.0.0.0", "--port", "8099", "--no-proxy-headers"]
