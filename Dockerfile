FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BASE_URL=https://api.tavily.com \
    GLOBAL_THROTTLE_INTERVAL=0.5 \
    KEY_THROTTLE_INTERVAL=1.0 \
    COOLDOWN_SECONDS=60.0 \
    REQUEST_TIMEOUT=60.0 \
    LOG_LEVEL=INFO

EXPOSE 8080

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
