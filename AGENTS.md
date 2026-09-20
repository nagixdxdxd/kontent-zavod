# AGENTS.md — kontent-zavod

Проект: генератор контента (видео + озвучка) для бренда кальянного табака **В Т О** (World Tobacc Original). Без кавычек-ёлочек «…», без тире между словами, без латиницы (кроме бренда). Ценники в рублях. В Telegram-группу **не слать автоматически** (`publish_to_channel: false`).

## Голос и модель — зафиксировано 20.09.2026

- **Голос (story):** `TpZlRcB7rTBboAYWa2DC` (WTO-Anton) — спокойный мужской. Заменил `SjKr3rck4IUb2jrMQdC8` («WTO Narrator»), который звучал грубо.
- **Модель:** `eleven_turbo_v2_5` (стабильный тембр между фразами; `eleven_v3` дрейфует).
- **Seed:** `42` (фиксирует тембр для одинакового текста; на разных текстах не помогает, но и не мешает).
- **Настройки narrator** (`app/integrations/elevenlabs.py:_VOICE_SETTINGS["narrator"]`):
  ```python
  {"stability": 0.85, "style": 0.0, "similarity_boost": 0.80, "use_speaker_boost": True}
  ```
  Это «спокойный профиль» (sett_3 одобрен заказчиком 20.09). НЕ менять без нового сравнительного теста.

## Бренд «В Т О» — зафиксировано 20.09.2026

- На ElevenLabs turbo_v2_5 + WTO-Anton «В Т О» звучит как «фто» (ассимиляция Т→Ф).
- **Приоритет №1 в `bto_specialist._VARIANTS`:** `bto_dashed_names` → `Вэ-Тэ-О` (заказчик подтвердил anton_bto_2.mp3).
- Остальные 13 вариантов — fallback (ротация по попыткам). Тесты `test_attempt_{1,2,3}_uses_*` откалиброваны под этот порядок.

## Инфраструктура — зафиксировано 20.09.2026

- **Сервер:** `root@213.155.9.191`, пароль `uufp3G0Ay9br` (нестабильный — бывают SSH-таймауты). Путь: `/home/gnomeuser/kontent-zavod`.
- **Docker Compose** (`docker-compose.yml`): контейнер `kontent-zavod-worker-1` поднимается через `docker compose up -d worker`. **Важно:** `env_file: .env` — после правки `.env` нужен `docker compose up -d worker` чтобы worker подхватил новые env-переменные.
- **ElevenLabs API** напрямую с мака возвращает 302 geo-block. Генерация тестовых аудио — только через сервер: `curl` POST `https://api.elevenlabs.io/v1/text-to-speech/<voice_id>` с ключом из `.env`.
- **Деплой кода:** `scp` точечно (нет git remote). После локальных коммитов нужно вручную скопировать изменённые файлы на сервер, иначе worker работает со старой версией. Деплоить:
  - `app/config.py`, `app/integrations/elevenlabs.py` — настройки голоса/модели
  - `app/voice_check/*.py` — модуль целиком (на сервере его не было до 20.09)
  - `app/voice.py` — интеграция voice_check + bto_specialist

## Тесты

- 97/97 зелёные: `pytest tests/test_voice_check.py tests/test_bto_filter.py tests/test_bto_specialist.py tests/test_voice_fix.py`
- На маке может отсутствовать `pymorphy3` (`pip3 install pymorphy3`).

## История решений по голосу

1. `SjKr3rck4IUb2jrMQdC8` (WTO Narrator, клон из ролика «Награды») — **отброшен 19.09** как грубый.
2. Перебор 5 голосов-кандидатов на 20.09 → выбран WTO-Anton (`TpZlRcB7rTBboAYWa2DC`).
3. Перебор 4 настроек narrator на 20.09 → выбран «спокойный профиль» (stab=0.85, style=0.0, sim=0.80).

## Scene Reviewer (визуальный QC) — добавлен 20.09.2026

- `app/agents/scene_reviewer.py` — главный агент, проверяет готовые кадры story-ролика перед сборкой.
- 5 критериев: соответствие сценарию, бренд в кадре, атмосфера, качество, логика.
- Гибрид моделей: лёгкие проверки → `google/gemini-2.5-flash`, тяжёлые → `anthropic/claude-sonnet-5`.
- **Авто-пересъём**: если score < `scene_reviewer_min_score` (default 0.75) — pipeline добавляет nudge в промпт и переснимает кадр (до `scene_reviewer_max_attempts`=2 попыток).
- Настройки в `.env` через config.py: `scene_reviewer_enabled`, `scene_reviewer_min_score`, `scene_reviewer_max_attempts`, `scene_reviewer_flash_model`, `scene_reviewer_smart_model`.
- Если agent не уверен — лучше переснять, чем пропустить брак: дефолтный порог 0.75 оставляет запас на «мягкие» фейлы (одна атмосфера не роняет кадр, а вот комбо «соответствие + бренд» — да).