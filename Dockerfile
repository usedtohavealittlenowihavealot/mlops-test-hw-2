FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS dependencies
WORKDIR /build
COPY requirements.lock .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.lock \
    && /opt/venv/bin/pip check \
    && /opt/venv/bin/pip uninstall -y pip

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG APP_VERSION=1.0.0
ENV PATH="/opt/venv/bin:$PATH" \
    APP_VERSION=$APP_VERSION \
    MODEL_NAME=mnist-12 \
    MODEL_PATH=/srv/inference/models/mnist-12.onnx \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.title="MNIST Inference" \
      org.opencontainers.image.version=$APP_VERSION
WORKDIR /srv/inference
RUN python -m pip uninstall -y pip
COPY --from=dependencies /opt/venv /opt/venv
COPY app/ ./app/
COPY models/ ./models/
RUN cd models && sha256sum -c SHA256SUMS
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=2s --start-period=10s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/v2/health/ready', timeout=1).close()"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--timeout-keep-alive", "5"]
