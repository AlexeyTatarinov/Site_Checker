FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    SITE_CHECKER_CONFIG=/app/config.yaml \
    SITE_CHECKER_DATA=/app/data \
    TZ=Europe/Moscow

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[push]" \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

EXPOSE 8000
CMD ["site-checker", "serve", "--host", "0.0.0.0", "--port", "8000"]
