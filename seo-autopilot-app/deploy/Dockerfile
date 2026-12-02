# deploy/Dockerfile — образ приложения «SEO-Автопилот».
# Сборка из корня приложения: docker compose -f deploy/docker-compose.yml up -d --build

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SEOAP_DATA_DIR=/app/data

WORKDIR /app

# зависимости — отдельным слоем (кэш между сборками)
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt   # DejaVu — кириллица в PDF

# код приложения (тесты и локальные данные в образ не попадают — см. .dockerignore)
COPY . .

# приложение работает не от root
RUN useradd --create-home --uid 1000 app && mkdir -p /app/data && chown -R app /app/data
USER app

# порты: 8000 (за Caddy наружу 80/443)
EXPOSE 8000

# --proxy-headers + forwarded-allow-ips: uvicorn доверяет X-Forwarded-* от Caddy
# (cookie получает флаг Secure, лимиты входа видят реальный IP клиента).
# Доверяем только соседям по docker-сети, а не всему интернету.
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "172.16.0.0/12,192.168.0.0/16,10.0.0.0/8"]
