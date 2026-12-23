FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m diona && mkdir -p /data && chown diona /data
USER diona
ENV DATA_DIR=/data
CMD ["uvicorn", "diona.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
