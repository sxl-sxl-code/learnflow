FROM python:3.11-slim AS runtime

ARG EMBEDDING_RUNTIME=cpu
ARG INSTALL_EVALUATION=false
ARG INSTALL_MCP=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/backend \
    HF_HOME=/app/data/huggingface

WORKDIR /app
COPY pyproject.toml ./
RUN pip install --upgrade pip && \
    if [ "$EMBEDDING_RUNTIME" = "cpu" ]; then \
      pip install 'torch>=2.4,<3' --index-url https://download.pytorch.org/whl/cpu; \
    elif [ "$EMBEDDING_RUNTIME" != "none" ]; then echo 'EMBEDDING_RUNTIME must be cpu or none' >&2; exit 1; fi && \
    python -c "import tomllib,os; from pathlib import Path; p=tomllib.loads(Path('pyproject.toml').read_text())['project']; d=list(p['dependencies']); d+=p['optional-dependencies']['embeddings'] if os.environ.get('EMBEDDING_RUNTIME')=='cpu' else []; d+=p['optional-dependencies']['mcp'] if os.environ.get('INSTALL_MCP')=='true' else []; d+=p['optional-dependencies']['eval'] if os.environ.get('INSTALL_EVALUATION')=='true' else []; Path('/tmp/runtime-requirements.txt').write_text(chr(10).join(d))" && \
    pip install -r /tmp/runtime-requirements.txt && playwright install --with-deps chromium

COPY alembic.ini ./
COPY alembic ./alembic
COPY backend ./backend
COPY scripts ./scripts/
COPY configs ./configs/
COPY datasets ./datasets/
RUN pip install --no-deps .

ENV OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false

RUN groupadd --system learnflow && useradd --system --gid learnflow --home /app learnflow \
    && mkdir -p /app/data/objects /app/data/huggingface /app/data/logs && chown -R learnflow:learnflow /app
USER learnflow

EXPOSE 8010
CMD ["uvicorn", "app.main:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8010"]
