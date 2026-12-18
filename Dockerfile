FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ src/
COPY frontend/ frontend/
COPY scripts/ scripts/
COPY LICENSE .
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
CMD ["python", "-m", "uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
