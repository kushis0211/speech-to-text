FROM python:3.11-slim

ARG WHISPER_MODEL=small
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WHISPER_MODEL=${WHISPER_MODEL} \
    PORT=7860 \
    HF_HOME=/home/appuser/.cache/huggingface

# CTranslate2 (faster-whisper backend) requires OpenMP runtime on Debian slim.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 appuser

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/

RUN mkdir -p "${HF_HOME}" && chown -R appuser:appuser /app /home/appuser

USER appuser

# Pre-download the Whisper model into HF_HOME so container startup stays fast.
RUN python -c "import os; from faster_whisper import WhisperModel; WhisperModel(os.environ['WHISPER_MODEL'], device='cpu', compute_type='int8')"

WORKDIR /app/backend

EXPOSE 7860

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
