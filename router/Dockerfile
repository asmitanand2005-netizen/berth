FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY berth_router berth_router
USER 65532
ENV PYTHONUNBUFFERED=1
# One process: slots and metrics are counted in memory.
CMD ["uvicorn", "berth_router.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
