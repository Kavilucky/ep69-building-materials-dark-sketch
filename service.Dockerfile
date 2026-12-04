# Сервис разбора заявки (эпизод 69, пример, образ не собирался).
FROM python:3.12-slim
RUN pip install --no-cache-dir "faster-whisper==1.2.1" "psycopg[binary]>=3.2,<4"
RUN useradd --create-home --uid 10001 app && mkdir -p /models && chown app /models
WORKDIR /app
COPY core.py service.py load_catalog.py ./
USER app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HOME=/models
EXPOSE 9000
CMD ["python", "/app/service.py"]
