FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt ./
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 cafe \
    && useradd --uid 10001 --gid 10001 --no-create-home cafe \
    && mkdir -p data backups \
    && chown cafe:cafe data backups

COPY bot.py cafe_menu.py calendar_fa.py settings.py storage.py telegram_api.py ./
COPY handlers/ ./handlers/

USER cafe
ENTRYPOINT ["python", "bot.py"]
