FROM python:3.11-slim

WORKDIR /app

# System deps:
#   libgomp1           — OpenMP runtime required by PaddleOCR/PaddlePaddle
#   libglib2.0-0       — Required by OpenCV (used internally by PaddleOCR)
#   libgl1             — OpenGL stub required by OpenCV headless
#   libpoppler-cpp-dev — Required by some PDF libraries
#   tesseract-ocr      — Fallback OCR engine (used if PaddleOCR unavailable)
#   tesseract-ocr-afr  — Afrikaans language pack for Tesseract fallback
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libcairo2-dev \
    pkg-config \
    libglib2.0-0 \
    libgl1 \
    libpoppler-cpp-dev \
    tesseract-ocr \
    tesseract-ocr-afr \
    && rm -rf /var/lib/apt/lists/*

# Force the system libgomp to load before PaddlePaddle's bundled copy.
# Without this the two OpenMP runtimes conflict and cause a native crash
# (munmap_chunk: invalid pointer) during PaddlePaddle initialisation.
ENV LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libgomp.so.1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-download PaddleOCR model weights so they are baked into the image.
# This avoids a ~150 MB download on first ECS task run (cold start).
# Models are stored at /root/.paddleocr/ inside the image.
RUN python -c "\
from paddleocr import PaddleOCR; \
PaddleOCR(use_angle_cls=True, lang='en', use_gpu=False, show_log=False); \
print('PaddleOCR models downloaded successfully')"

COPY . .

# JOB=1|2|3 is injected by EventBridge container overrides
CMD ["python", "-m", "app.main"]
