FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip setuptools wheel \
    && pip install --prefer-binary -r requirements.txt \
    && python -c "from pytgcalls import PyTgCalls; from pytgcalls import filters; from pytgcalls.types import Device, Direction, ExternalMedia, MediaStream, RecordStream, StreamFrames; from pytgcalls.types.raw import AudioParameters; from ntgcalls import MediaSource; print('deps OK')"

COPY . .

CMD ["python", "newulimate.py"]
