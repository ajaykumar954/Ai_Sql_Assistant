# Backend image. Build context: repository root.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HOME=/app/storage/hf_cache
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
# CPU-only torch keeps the image small (no GPU is assumed).
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu torch \
 && pip install -r backend/requirements.txt
COPY backend backend
COPY documents documents
COPY scripts scripts
COPY database database
WORKDIR /app/backend
RUN useradd --create-home appuser && mkdir -p /app/storage/chroma /app/storage/uploads /app/storage/hf_cache \
 && chown -R appuser /app/storage
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/api/health', timeout=4).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
