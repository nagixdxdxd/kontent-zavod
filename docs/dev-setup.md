# Dev Setup

## Prerequisites
- Docker + Docker Compose
- Python 3.11+
- Node.js 20+ (only for local Remotion dev outside Docker)

## Quick start

```bash
# 1. Copy env and fill in your tokens
cp .env.example .env
# Edit .env — минимум: TELEGRAM_BOT_TOKEN, TELEGRAM_ADMIN_IDS

# 2. Start infrastructure (Postgres, Redis, MinIO)
make up

# 3. Apply migrations and create S3 buckets
make migrate
# or: bash scripts/bootstrap.sh

# 4. Run bot (local, outside Docker)
make bot

# 5. Run ARQ worker (separate terminal)
make worker
```

## Testing the pipeline
1. Open Telegram, find your bot.
2. Send `/start` — бот зарегистрирует тебя как admin (если твой ID в `TELEGRAM_ADMIN_IDS`).
3. Send `/new Тест онбординга` → бот спросит описание → отправь текст.
4. Задача появится в БД со статусом `queued`.
5. Воркер подхватит задачу, прогонит заглушки, переведёт статус в `review`.
6. Бот пришлёт сообщение с кнопками «Принять / Доработать / Отклонить».
7. «Принять» → фиктивная публикация в `TELEGRAM_CHANNEL_ID`.

## Команды бота
| Команда | Описание |
|---|---|
| `/new [заголовок]` | Новая задача, FSM ждёт исходник |
| `/draft <текст>` | Задача с готовым сценарием |
| `/queue` | Последние 10 задач |
| `/status <id>` | Статус задачи |
| `/archive [query]` | Поиск по опубликованным |

## Полезные ссылки
- MinIO Console: http://localhost:9001 (minioadmin / minioadmin)
- Remotion render service: http://localhost:3001/health

## Проверка smoke-тестов
```bash
make test
# или: pytest tests/ -v
```

## Переменные окружения (обязательные для старта)
| Переменная | Значение |
|---|---|
| `TELEGRAM_BOT_TOKEN` | От @BotFather |
| `TELEGRAM_CHANNEL_ID` | ID приватного канала (число, со знаком минус) |
| `TELEGRAM_ADMIN_IDS` | Твой Telegram user ID (через запятую) |
| `OPENROUTER_API_KEY` | Для агентов-сценаристов через OpenRouter (можно оставить пустым — заглушки работают) |
| `OPENROUTER_MODEL` | Например `anthropic/claude-sonnet-4.5` или `openai/gpt-4o` |

Остальные ключи (ElevenLabs, HeyGen, Higgsfield) нужны только на неделе 2–3.
