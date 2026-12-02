# deploy/Dockerfile — образ приложения «SEO-Автопилот».
# Сборка из корня приложения: docker compose -f deploy/docker-compose.yml up -d --build

FROM python:3.11-slim

WORKDIR /app

# зависимости — отдельным слоем (кэш между сборками)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# код приложения
COPY . .

# порты: 8000 (за Caddy наружу 80/443)
EXPOSE 8000

# --proxy-headers + forwarded-allow-ips: uvicorn доверяет заголовкам
# X-Forwarded-Proto от Caddy → cookie сессии честно получает флаг Secure на HTTPS
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
