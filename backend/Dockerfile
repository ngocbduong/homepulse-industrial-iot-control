FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# Run as an unprivileged user; /app/data is created here so the named volume inherits its ownership.
RUN useradd --create-home --uid 10001 homepulse && mkdir -p /app/data && chown -R homepulse /app/data
USER homepulse

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
