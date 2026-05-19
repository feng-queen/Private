FROM python:3.12-slim

WORKDIR /app

# Install system dependencies (if needed)
RUN apt-get update && apt-get install -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create data directory for SQLite
RUN mkdir -p /app/data
VOLUME /app/data

EXPOSE 8080

CMD sh -c "gunicorn -w 2 -b 0.0.0.0:${PORT:-8080} --access-logfile - --error-logfile - app:app"
