FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data \
    FORWARDED_ALLOW_IPS=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The app runs as this unprivileged user. The entrypoint starts as root only to hand
# ./data to it (older installs created it as root), then drops privileges.
RUN groupadd --system --gid 1000 app && useradd --system --uid 1000 --gid app --no-create-home app

COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh && mkdir -p /data && chown app:app /data

EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
ENTRYPOINT ["docker-entrypoint.sh"]
# --proxy-headers trusts X-Forwarded-For only from FORWARDED_ALLOW_IPS (private networks by default,
# where a reverse proxy or tunnel on your server connects from). Requests straight from the internet can't spoof it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
