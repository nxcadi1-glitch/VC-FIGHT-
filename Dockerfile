FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=UTC \
    NEO_PATH=/data/neo

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY Ddos_auto.py /app/Ddos_auto.py

RUN mkdir -p /data
VOLUME ["/data"]

WORKDIR /data

CMD ["python", "/app/Ddos_auto.py"]
