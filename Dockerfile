FROM python:3.12.10-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock.txt .
RUN pip install --no-cache-dir --timeout 90 --retries 3 -r requirements.lock.txt
COPY sample_app ./sample_app
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "sample_app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--limit-concurrency", "64"]
