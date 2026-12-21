FROM python:3.12-slim
RUN pip install --no-cache-dir pymysql==1.1.2
ENV PYTHONUNBUFFERED=1 TZ=Asia/Shanghai DATA_DIR=/data PORT=8093
WORKDIR /app
COPY app.py ./
COPY templates ./templates
COPY vendor ./vendor
COPY mcp ./mcp
RUN useradd -r -u 10001 fleet && mkdir -p /data && chown -R 10001:10001 /data /app
USER 10001
EXPOSE 8093
HEALTHCHECK --interval=30s --timeout=4s --retries=3 CMD python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8093/healthz',timeout=3)"
CMD ["python3","-u","app.py"]
