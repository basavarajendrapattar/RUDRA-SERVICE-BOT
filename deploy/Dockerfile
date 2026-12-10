FROM python:3.13-slim
RUN useradd -r -u 10001 kbpipe && mkdir /app /data && chown kbpipe /data
WORKDIR /app
COPY pyproject.toml README.md ./
COPY kbpipe ./kbpipe
COPY web ./web
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER kbpipe
VOLUME /data
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8080')+'/api/v1/health')"
# PORT is honoured for hosts such as Render/Railway/Fly. Set KB_PUBLIC_DEMO=northwind to seed a sample store and enable the no-login demo.
ENV PORT=8080
CMD ["sh", "-c", "[ -f /data/config.json ] || python -m kbpipe init /data; [ -z \"$KB_PUBLIC_DEMO\" ] || python -m kbpipe -c /data/config.json seed-demo --slug \"$KB_PUBLIC_DEMO\"; exec python -m kbpipe -c /data/config.json --json-logs serve --host 0.0.0.0 --port \"$PORT\""]
