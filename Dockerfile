FROM python:3.12-slim-bookworm AS whisper

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    XDG_CACHE_HOME=/cache

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home bot \
    && mkdir -p /cache \
    && chown 10001:10001 /cache

WORKDIR /app
COPY pyproject.toml README.md ./
COPY bot ./bot
COPY extractor ./extractor

# CPU-only Torch avoids large CUDA downloads on the VM.
RUN python -m pip install --no-cache-dir torch==2.11.0+cpu --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install --no-cache-dir .

USER 10001:10001
CMD ["python", "-m", "bot.main"]

FROM whisper AS gigaam
USER root
# Same GigaAM revision and ONNX export as the CPU benchmark.
ADD --checksum=sha256:b447338955b6f4bbc19714593a3cb0e58dc858736335648eb1a0dcc7235206fb https://codeload.github.com/salute-developers/GigaAM/tar.gz/e9bbf2e773eedd217c6f0d3b89b9728c41332b7d /tmp/gigaam.tar.gz
RUN python -m pip install --no-cache-dir torchaudio==2.11.0+cpu \
        --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install --no-cache-dir /tmp/gigaam.tar.gz \
    && rm /tmp/gigaam.tar.gz
RUN --mount=type=cache,id=gigaam-e9bbf2e,target=/var/cache/gigaam,sharing=locked \
    OMP_NUM_THREADS=2 python -c 'from gigaam import load_model; load_model("v4_rnnt", device="cpu", download_root="/var/cache/gigaam").to_onnx("/gigaam-onnx"); load_model("vad", device="cpu", download_root="/var/cache/gigaam").to_onnx("/gigaam-onnx")'
USER 10001:10001

# Keep plain docker build and non-GigaAM deployments compatible.
FROM whisper AS standalone
