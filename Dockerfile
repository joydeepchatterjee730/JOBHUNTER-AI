# JOBHUNTER AI — Containerized Worker & Dashboard Image
# Secrets (.env, secrets/, database/vault/) are NEVER baked into the image; mount at runtime.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=8787

RUN useradd -m -u 10001 jobhunter && mkdir -p /app && chown jobhunter:jobhunter /app
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=jobhunter:jobhunter . /app

USER jobhunter

EXPOSE 8787

HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/ops/status', timeout=5)"

CMD ["python", "dashboard/local_server.py"]
