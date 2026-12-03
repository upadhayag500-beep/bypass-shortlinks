FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PORT=8080 \
    HOST=0.0.0.0

WORKDIR /app

# Install Node.js (for userscript syntax checks) and curl (for healthcheck)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    nodejs \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies + Playwright Chromium with OS libraries
COPY requirements.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && playwright install --with-deps chromium

# Copy repository userscripts, domain rules, and Telegram bot code
COPY supported_sites.txt MonkeyConfig-Mod.js ./
COPY extra_bypasses ./extra_bypasses
COPY Bypass_Shortlinks*.user.js ./
COPY bot ./bot

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=8s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-8080}/health || exit 1

CMD ["python", "-m", "bot"]
