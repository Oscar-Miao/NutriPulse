FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    NUTRIPULSE_DB=/app/data/nutripulse.sqlite3 \
    NUTRIPULSE_BACKUP_DIR=/app/data/backups \
    NUTRIPULSE_REPORT_FONT=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates \
       fonts-wqy-zenhei \
       tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY server/requirements.txt /app/server/requirements.txt
RUN pip install --no-cache-dir -r /app/server/requirements.txt

COPY server /app/server

RUN mkdir -p /app/data/backups

WORKDIR /app/server
EXPOSE 8787

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import signal,socket;signal.alarm(4);s=socket.create_connection(('127.0.0.1',8787),3);s.sendall(b'GET /api/v1/health HTTP/1.0\r\nHost: localhost\r\n\r\n');r=s.recv(64);s.close();assert b' 200 ' in r"

CMD ["python", "run.py"]
