# syntax=docker/dockerfile:1.7
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/appuser \
    TORCHINDUCTOR_CACHE_DIR=/home/appuser/.cache/torchinductor

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
      curl \
      libgl1 \
      libglib2.0-0 \
      tesseract-ocr \
    && groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash appuser \
    && mkdir -p /home/appuser/.cache/torchinductor \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./

RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_CACHE_DIR=/root/.cache/pip python -m pip install --upgrade "pip>=24.3.1" setuptools wheel

ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_CACHE_DIR=/root/.cache/pip pip install --prefer-binary --index-url "$TORCH_INDEX_URL" \
      "torch>=2,<3" \
      "torchvision>=0.17,<1"

COPY --from=shreckconfig / /tmp/shreckconfig
RUN pip install --no-deps /tmp/shreckconfig

COPY --from=shreckdoc / /tmp/shreckdoc
RUN pip install --no-deps /tmp/shreckdoc

COPY --from=shreckrules / /tmp/shreckrules
RUN pip install --no-deps /tmp/shreckrules

RUN --mount=type=cache,target=/root/.cache/pip \
    PIP_CACHE_DIR=/root/.cache/pip python -c 'import re, subprocess, tomllib; project = tomllib.load(open("pyproject.toml", "rb"))["project"]; requirements = [item for item in project["dependencies"] if re.match(r"^\s*([A-Za-z0-9_.-]+)", item).group(1).lower() not in {"shreckconfig", "shreckdoc", "shreckrules"}]; subprocess.run(["pip", "install", "--prefer-binary", "--index-url", "https://pypi.org/simple", "--timeout", "120", "--retries", "10", *requirements], check=True)'

COPY app ./app
COPY scripts ./scripts
COPY default ./default

RUN pip install --no-deps -e . \
    && chown -R appuser:appuser /app /home/appuser

USER appuser

EXPOSE 8100
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]
