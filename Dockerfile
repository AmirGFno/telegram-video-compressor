# Image for the bot itself: Python + FFmpeg, nothing else.
FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY compressor/ ./compressor/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Videos up to 2 GB need a generous tmp space; mount a volume at /var/tmp/videos
# and set TEMP_DIR=/var/tmp/videos if the container disk is small.
RUN mkdir -p /var/tmp/videos

CMD ["python", "-m", "compressor"]
