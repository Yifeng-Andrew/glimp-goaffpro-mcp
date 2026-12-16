FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Amsterdam

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt pyproject.toml /app/
COPY glimp_goaffpro/ /app/glimp_goaffpro/
COPY remote_app/ /app/remote_app/
COPY tests/ /app/tests/

RUN pip install --no-cache-dir -r /app/requirements.txt \
    && pip install --no-cache-dir --no-deps -e /app

EXPOSE 8766

CMD ["python", "-m", "remote_app.server"]
