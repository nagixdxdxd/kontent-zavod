FROM python:3.11-slim

WORKDIR /app

# fonts-paratype даёт PT Sans — шрифт субтитров из стайл-кита; без него
# libass молча подставляет дефолтный и субтитры выглядят чужими.
# git — снапшоты и откат правок Доктора (rsync-деплой .git на сервер не таскает,
# репозиторий инициализируется там на лету).
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev ffmpeg fonts-paratype git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
RUN pip install --no-cache-dir -e ".[dev]"

COPY . .

# CMD is overridden per service in docker-compose
CMD ["python", "-m", "app.bot.bot"]
