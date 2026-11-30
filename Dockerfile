FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app:/app/packages

# libmagic — визначення типу файлу; curl — для healthcheck
#
# fonts-wine — інвойси. Макет замовника набрано шрифтом Tahoma, а його
# немає ні в Debian, ні в правах на поширення. Цей пакет дає метрично
# сумісну заміну, зроблену саме для таких випадків: ширина кожного рядка
# збігається з оригіналом, тому опис послуг не налізає на сусідню
# колонку. Без нього рахунок усе одно складеться, і поломку побачить уже
# контрагент — тому бот міряє ширину на старті й кричить у лог, якщо
# шрифт підмінили.
#
# LibreOffice тут більше немає. Рахунок малюється за координатами
# (fxcore/invoices/layout.py), і разом із конвертацією пішли п'ять секунд
# на кожен рахунок та кількасот мегабайтів образу.
# fonts-liberation-sans-narrow — вузький Arial Narrow для щільних таблиць.
# Набрано Arial Narrow, і це не естетика: у таблиці десять колонок на
# 551 пункт, звичайний Arial ширший приблизно на чверть і опис наліз би
# на кількість. Пакет окремий тому, що fonts-liberation кладе лише Mono,
# Sans і Serif — вузьких накреслень у ньому немає зовсім. Перевірено на
# самому образі, а не припущено: перший раз ми саме на такому припущенні
# й погоріли з Tahoma.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libmagic1 curl \
        fonts-wine fonts-liberation fonts-liberation-sans-narrow \
        fonts-dejavu fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*

# uv — швидкий менеджер залежностей
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

WORKDIR /app

# спочатку тільки маніфест — шар кешується й не перезбирається на кожну правку коду
COPY pyproject.toml ./
RUN uv pip install --system --no-cache -r pyproject.toml

COPY . .

EXPOSE 8000
CMD ["uvicorn", "services.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
