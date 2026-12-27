FROM python:3.12-slim-bookworm

WORKDIR /opt/boundless-canvas

COPY requirements.txt requirements-colab.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-colab.txt

COPY src ./src
COPY deploy/gateway_config.example.json ./gateway_config.example.json

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    H3_CONFIG=/etc/boundless-canvas/config.json \
    H3_DATA=/var/lib/boundless-canvas \
    H3_HOST=0.0.0.0 \
    H3_PORT=18117

EXPOSE 18117

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18117/health', timeout=3)"

CMD ["python", "src/gateway.py"]
