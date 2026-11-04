FROM python:3.12.12-slim-bookworm
RUN pip install --no-cache-dir uv==0.9.5
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY pawnshop ./pawnshop
RUN uv sync --frozen --no-dev
RUN useradd --uid 10001 --create-home pawnshop && mkdir /data && chown pawnshop /data
ENV PAWNSHOP_DATA_DIR=/data
USER pawnshop
EXPOSE 8787
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health',timeout=3)"]
CMD ["/app/.venv/bin/uvicorn", "pawnshop.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8787", "--workers", "1"]
