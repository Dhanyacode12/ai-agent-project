# Northstar internal assistant: one image, used by both compose services.
# Secrets are NOT in the image: .env is excluded (.dockerignore) and passed at runtime.
FROM debian:bookworm-slim

# Same uv version as the project lock workflow (pyproject: uv >= 0.13.5).
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    HF_HOME=/opt/hf-cache \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

# The lock file selects CUDA builds of PyTorch on Linux (several GB of NVIDIA
# libraries). The container has no GPU, so these packages are skipped and the
# same PyTorch version is installed from the official CPU-only index instead.
ARG TORCH_VERSION=2.14.1
ARG SKIP_GPU="--no-install-package torch --no-install-package triton \
 --no-install-package cuda-bindings --no-install-package cuda-pathfinder \
 --no-install-package cuda-toolkit --no-install-package nvidia-cublas \
 --no-install-package nvidia-cuda-cupti --no-install-package nvidia-cuda-nvrtc \
 --no-install-package nvidia-cuda-runtime --no-install-package nvidia-cudnn-cu13 \
 --no-install-package nvidia-cufft --no-install-package nvidia-cufile \
 --no-install-package nvidia-curand --no-install-package nvidia-cusolver \
 --no-install-package nvidia-cusparse --no-install-package nvidia-cusparselt-cu13 \
 --no-install-package nvidia-nccl-cu13 --no-install-package nvidia-nvjitlink \
 --no-install-package nvidia-nvshmem-cu13 --no-install-package nvidia-nvtx"

WORKDIR /app

# 1) Dependencies (cached layer): exact versions from uv.lock, Python from .python-version.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project $SKIP_GPU \
    && uv pip install --python /app/.venv/bin/python --no-deps --no-cache \
       "torch==${TORCH_VERSION}" --index-url https://download.pytorch.org/whl/cpu \
    && rm -rf /root/.cache

# 2) Bake the local embedding model into the image, so the container starts offline.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"

# 3) Application code and the reproducible fictional fixtures.
COPY src ./src
COPY app.py ./
COPY pages ./pages
COPY data/raw ./data/raw
COPY data/database/company.db ./data/database/company.db
COPY data/evaluation ./data/evaluation
# --inexact keeps the CPU-only torch installed above. Only the small runtime
# data folders are made writable for the non-root user (no copy of .venv).
RUN uv sync --frozen --no-dev --inexact $SKIP_GPU \
    && python -c "import torch; assert not torch.cuda.is_available(); print('torch', torch.__version__)" \
    && mkdir -p data/index data/feedback data/generated \
    && chown -R app:app /app/data \
    && rm -rf /root/.cache

# No network needed for the embedding model at runtime.
ENV HF_HUB_OFFLINE=1
USER app

EXPOSE 8501 8000
# Default: the Streamlit app. docker-compose.yml also starts the FastAPI service.
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
