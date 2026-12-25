FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY mock_gpu mock_gpu
USER 65532
ENV PYTHONUNBUFFERED=1
# On SIGTERM uvicorn stops accepting and waits for running answers to finish.
CMD ["uvicorn", "mock_gpu.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
