FROM python:3.12-slim-bookworm

ARG INSTALL_EXTRAS=onnx,mqtt,crypto
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN if [ -n "$INSTALL_EXTRAS" ]; then \
        pip install ".[$INSTALL_EXTRAS]"; \
    else \
        pip install .; \
    fi

COPY config ./config
RUN useradd --create-home --uid 10001 shelf \
    && mkdir -p /app/data \
    && chown -R shelf:shelf /app/data /app/config
USER shelf:shelf

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"

CMD ["shelf-inspect", "serve", "--config", "/app/config"]
