from __future__ import annotations

import sys

from loguru import logger
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://kz:kz@localhost:5432/kontent_zavod"
    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: str = (
        ""  # used for presigned URLs; defaults to s3_endpoint_url if empty
    )
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket_raw: str = "kz-raw"
    s3_bucket_renders: str = "kz-renders"
    s3_region: str = "us-east-1"

    telegram_bot_token: str = ""
    telegram_channel_id: str = ""
    # Отправка готовых роликов в группу. Адрес может быть задан, а отправка
    # выключена: заказчик просил не слать в общий чат пробные прогоны, пока
    # формат обкатывается (17.08).
    publish_to_channel: bool = False
    telegram_admin_ids: str = ""

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "anthropic/claude-sonnet-5"
    openrouter_referer: str = "https://github.com/kontent-zavod"
    openrouter_title: str = "kontent-zavod"
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1"

    # Модель сценаристов (история/диалог/монолог/legacy-скрипт). Sonnet 5 на
    # длинных промптах с базой знаний сжигал весь max_tokens на скрытое
    # рассуждение и возвращал пустой ответ (задача #46, «empty LLM response»).
    # Младший Sonnet пишет сценарий сразу. Пусто — берётся openrouter_model.
    scriptwriter_model: str = "anthropic/claude-sonnet-4.5"

    elevenlabs_api_key: str = ""

    # 20.09: выбор TTS-провайдера для `voice.speak`. По умолчанию —
    # elevenlabs (исторический). OpenAI gpt-4o-mini-tts включается через
    # TTS_PROVIDER=openai в .env — для русского даёт стабильные ударения,
    # если слова уже размечены через stress.py + переданы instructions
    # (`openai_tts_instructions`).
    tts_provider: str = "elevenlabs"  # "elevenlabs" | "openai"
    # Голос и модель OpenAI TTS (используются, если TTS_PROVIDER=openai).
    # 20.09 v13: голос echo одобрен заказчиком — ровный, без театральности.
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "echo"
    # Инструкции модели про ударения. Если пусто — openai_tts берёт
    # встроенный DEFAULT_INSTRUCTIONS.
    openai_tts_instructions: str = ""

    # Расстановка ударений (U+0301) в тексте перед синтезом — app/stress.py.
    # Заказчик 20.08: «нужно поработать с ударениями». Флаг — аварийный
    # выключатель, если метки вдруг начнут мешать голосу, а не помогать.
    voice_stress_marks: bool = True
    # Омографы и незнакомые слова размечает языковая модель по смыслу фразы.
    voice_stress_context: bool = True

    # AI-аудит озвучки: LLM слушает синтез и ищет брак (ударения, разрывы,
    # числа). Заказчик 17.09: «давай связку GPT как основной и GigaAM как
    # помощник для сложных слов». Отключить, если съедает бюджет или тормозит
    # сборку: voice_check_enabled=False → старая проверка через voice_qc.
    voice_check_enabled: bool = True
    # Модель аудитора. openai/gpt-audio через OpenRouter не делает inference
    # по audio (audio_tokens растут, но ответ «начинаю анализ» без анализа).
    # Бенчмарк 19.09 на 6 моделях Gemini через OpenRouter — лучшая:
    # google/gemini-3.1-flash-lite (3 сек, $0.0004 за фразу, нашла баги в
    # тесте). 2.5-flash-lite ещё дешевле ($0.0001) но пропускает проблемы.
    # 2.5-pro/3.1-pro-preview — слишком медленные (12+ сек) для пайплайна.
    # 20.09 v2: anthropic/claude-sonnet-5 — фоно точный, но через OpenRouter
    # НЕ поддерживает input audio (404 "No endpoints found that support input
    # audio"). Переключились на anthropic/claude-sonnet-4.5 — и он тоже отдаёт
    # ровно этот 404: у Anthropic на OpenRouter нет аудио-входа ни у одной
    # версии. Проверка молча падала на каждом дубле с 20.09, а `speak()`
    # считал такой дубль просто «не чистым» — то есть слухового контроля не
    # было вовсе, и брак уходил в ролик. Замер 23.09 на живом mp3:
    # sonnet-4.5 → 404, gemini-3.1-flash-lite и gemini-2.5-flash → отвечают
    # и верно называют ударную гласную. Возвращаемся к победителю бенчмарка
    # 19.09. НЕ ставить сюда модель Anthropic, пока OpenRouter не откроет им
    # input audio.
    voice_check_model: str = "google/gemini-3.1-flash-lite"
    # GigaAM — локальный ASR (Сбер), лучший для русской фонетики. Помогает
    # там, где WhisperX ошибается: «полторы тысячи» → «палторы тысячи» и т.п.
    # Если установлен (`pip install gigaam`) — включается автоматически.
    voice_check_gigam: bool = False  # auto-detect при первом импорте
    # Сколько попыток синтеза делать после плохого аудита, прежде чем сдаться.
    # Замер 26.09 на сценарии v13: кадру 7 понадобилось ВОСЕМЬ дублей, остальным
    # хватило одного-пяти. При лимите 5 этот кадр не прошёл бы вовсе, и строгие
    # ворота из гарантии превратились бы в блокировку задачи. Решение поднять
    # было записано ещё 26.09, но в код не попало — исправлено 30.09.
    voice_check_max_attempts: int = 10
    # Наружу выходит только дубль, прошедший все блокирующие проверки; иначе
    # `voice.NotClean`. Включено 26.09 по решению заказчика («мне нужно 100»).
    # Разница принципиальная: при False функция возвращает лучший-из-плохих, и
    # брак уходит в ролик молча, сколько бы проверок мы ни добавили. При True
    # кадр либо чистый, либо задача падает с описанием, что именно не так.
    # Запас по попыткам обязателен: замер 26.09 на сценарии v13 — кадру 7
    # понадобилось 8 дублей, при лимите 4 он бы не прошёл вовсе, и строгие
    # ворота из гарантии превратились бы в блокировку.
    voice_strict: bool = True
    # --- Scene Reviewer (визуальный QC кадров story-ролика) ---
    # Real-time проверка готовых кадров через VLM после генерации. Если оценка
    # ниже scene_reviewer_min_score — pipeline переснимает кадр с уточнённым
    # промптом (max scene_reviewer_max_attempts попыток). Гибрид моделей:
    # лёгкие проверки (атмосфера, качество) идут на Flash, тяжёлые
    # (соответствие, логика, бренд) — на Sonnet 5.
    # 20.09: ужесточены проверки — min_score 0.75 → 0.85 → 1.0, hard-fail на
    # критичных (matches_speech/brand), промпты трактуют сомнение как брак.
    # 1.0 = кадр должен пройти ВСЕ проверки идеально; любой fail = reshoot.
    scene_reviewer_enabled: bool = True
    scene_reviewer_min_score: float = 1.0
    # 30.09: было 2. Темп подняли до плана на каждые пять секунд речи, и
    # сценарист стал писать по двадцать с лишним планов на минуту вместо
    # восьми. Порог приёмки при этом остался 1.0, а запас по попыткам — нет:
    # каждый лишний план это лишний шанс уронить всю задачу, и прогон встал на
    # кадре 0 дважды подряд (score 0.30 — модель не нарисовала второго
    # человека и запорола руки). Тот же урок, что записан рядом про голос:
    # строгие ворота без запаса по попыткам превращаются из гарантии в
    # блокировку.
    scene_reviewer_max_attempts: int = 4
    scene_reviewer_flash_model: str = "google/gemini-2.5-flash"
    scene_reviewer_smart_model: str = "anthropic/claude-sonnet-5"
    # Если хоть одна из этих проверок упала — кадр автоматически брак,
    # независимо от общего score. Список имён проверок (matches_speech/brand).
    scene_reviewer_hard_fail: tuple[str, ...] = (
        "matches_speech", "brand", "jar_authentic",
    )
    # Best-of-N (20.09 v4): генерируем N кадров параллельно, выбираем лучший
    # через scene_reviewer. 1 = старое поведение (один кадр). 2 = две попытки
    # в один заход. Стоит ×N кредитов, но резко снижает брак в первой попытке.
    scene_reviewer_best_of_n: int = 2
    # Кадр, не прошедший проверки, НЕ попадает в ролик: переснимаем до
    # правильного, а если за `scene_reviewer_max_attempts` не вышло — задача
    # падает с `scene_reviewer.FrameNotClean`. Включено 28.09 по решению
    # заказчика. Смысл тот же, что у `voice_strict`: пока pipeline писал «беру
    # лучший из N», брак уезжал в ролик молча, сколько бы проверок мы ни
    # добавили.
    #
    # Лимит попыток — не про терпение, а про деньги: при `best_of_n = 2` это
    # до 20 картинок на один кадр. Упёрлись в лимит — значит промпт кадра
    # неудачный, и добавлять попытки бессмысленно, надо править промпт.
    visual_strict: bool = True
    # Сколько запросов с картинками к VLM держим в воздухе одновременно.
    # Ворота шлют проверки пачкой: `best_of_n` кандидатов × 6 проверок, и на
    # замере 28.09 двенадцать параллельных запросов упёрлись в in-flight-бюджет
    # счёта OpenRouter (`402 in_flight_budget_exhausted`) — проверки не
    # состоялись, и годные кадры оказались заблокированы. 4 проходит без
    # отказов; поднимать стоит только вместе с бюджетом счёта.
    vlm_max_parallel: int = 4
    # Route ONLY ElevenLabs through this proxy (http/https/socks5 URL). Needed
    # because ElevenLabs geo-blocks the Timeweb ASN; everything else reaches its
    # APIs directly. Empty = direct connection (no proxy).
    elevenlabs_proxy: str = ""
    # Модель синтеза. Заказчик 08.09 ждал v3 («ты же поставил версию 3»), а в
    # коде была зашита multilingual_v2. v3 понимает метки ударения U+0301 и
    # аудио-теги, но stability принимает только 0 / 0.5 / 1 — см. elevenlabs.py.
    # 30.09: основная модель — eleven_v4 (голос WTO-Mikhail). stability у v4
    # снова шкала, квантование в elevenlabs.py касается только v3.
    elevenlabs_model: str = "eleven_v4"
    # legacy / fallback voice. 30.09 — WTO-Mikhail, основной голос бренда:
    # раньше пустая строка оставляла роль без голоса и синтез падал.
    elevenlabs_voice_id: str = "a2cWmGM4AUuNsHwInFjF"
    elevenlabs_voice_id_ambassador: str = ""
    elevenlabs_voice_id_partner: str = ""
    elevenlabs_voice_id_trainer: str = ""
    heygen_api_key: str = ""
    heygen_avatar_id: str = ""  # legacy / fallback avatar (личный аватар амбассадора)
    heygen_avatar_id_ambassador: str = ""
    heygen_avatar_id_partner: str = ""
    heygen_avatar_id_trainer: str = ""
    heygen_voice_id: str = "56998e7e43994a83841da3cb3f7c286b"
    # Concurrency limits for fan-out generation. HeyGen typically caps at
    # 2–5 parallel renders per account tier; ElevenLabs allows more.
    heygen_concurrency: int = 5
    kling_concurrency: int = 3  # fal Kling i2v throughput, conservative
    elevenlabs_concurrency: int = 4  # ElevenLabs Starter plan caps at 5 concurrent
    illustrator_concurrency: int = 6

    def voice_for(self, speaker: str) -> str:
        """Pick an ElevenLabs voice id by speaker role, with fallback."""
        mapping = {
            "ambassador": self.elevenlabs_voice_id_ambassador,
            "partner": self.elevenlabs_voice_id_partner,
            "trainer": self.elevenlabs_voice_id_trainer,
        }
        return mapping.get(speaker) or self.elevenlabs_voice_id

    def avatar_for(self, speaker: str) -> str:
        """Pick a HeyGen avatar id by speaker role, with fallback."""
        mapping = {
            "ambassador": self.heygen_avatar_id_ambassador,
            "partner": self.heygen_avatar_id_partner,
            "trainer": self.heygen_avatar_id_trainer,
        }
        return mapping.get(speaker) or self.heygen_avatar_id

    # --- AI-монтажёр: сборка ролика из отснятого исходника ---
    # Транскрибация с пословными таймкодами (нужна для резов и субтитров).
    whisper_model: str = "whisper-1"
    # Скилл Watch: шаг раскадровки исходника скринами, сек.
    montage_watch_interval_sec: int = 10
    # Порог тишины для вырезания пауз.
    montage_silence_db: int = -32
    montage_min_silence_sec: float = 0.45
    # Подушка вокруг оставляемого фрагмента, чтобы не рубить слова. 0.10 на
    # живой речи обрезало окончания на быстром темпе — поднято по факту.
    montage_keep_pad_sec: float = 0.18
    # Ускорение готового монтажа (лайфхак удержания).
    montage_speed: float = 1.15
    # Отбор дублей: выбрасывать фальстарты, повторы и реплики съёмочной группе.
    montage_take_selection: bool = True
    montage_stylekit: str = "wto"
    montage_stylekits_dir: str = "stylekits"
    # Стоковые биролы. Без ключей блок биролов просто пропускается.
    pexels_api_key: str = ""
    pixabay_api_key: str = ""
    montage_max_broll: int = 6

    # --- Говорящая голова: ElevenLabs + липсинк Higgsfield по портрету ---
    # Цепочка, которой собран wto_history.mp4. Включается PIPELINE_MODE=talkinghead.
    talkinghead_portrait: str = "assets/portrait_ambassador.jpg"
    talkinghead_speaker: str = "ambassador"
    talkinghead_prompt: str = (
        "A confident bearded man in a black shirt speaks calmly to camera in a premium "
        "tobacco lounge. Natural head movement, steady eye contact, no gestures."
    )
    # Очередь Higgsfield бывает длиннее самой генерации — 10 минут не хватает.
    talkinghead_poll_timeout_sec: float = 2700.0

    remotion_service_url: str = "http://localhost:3001"
    # Ссылка на тест во внешней платформе (MOTIVITY). Пока пусто — тест живёт в
    # самом боте, ссылка ведёт туда. Заполнить, когда платформу подключат: тогда
    # в подписи будет её адрес, а не бот. Домен-заглушку сюда не писать: адрес
    # `https://motivity.example/test/` уходил в группу мёртвым, `.example`
    # зарезервирован стандартом и не существует.
    lms_test_link_base: str = ""
    # Имя бота для ссылки-приглашения под роликом. Пусто — спросим у Телеграма
    # сами при первой отправке и запомним.
    telegram_bot_username: str = ""
    # Тест к уроку: сколько вопросов и сколько процентов верных нужно для зачёта.
    # Пять вопросов и 70% дают порог 4/5: три из пяти набираются угадыванием.
    quiz_questions: int = 5
    quiz_pass_percent: int = 70
    # Кому доступна команда /results — успеваемость сотрудников по тестам.
    # Список закрытый и НЕ совпадает с администраторами бота: снимать ролики и
    # смотреть, кто как сдал, — разные права. Имена без «собачки», через запятую.
    results_viewers: str = "WTO_EXTRACT,NikaNika011,WTOX_CIGARHOOKAH,nagixdxd"

    # Live read-only dashboard served from the bot process. Empty token = open.
    dashboard_port: int = 8090
    dashboard_token: str = ""

    # Вкладка «Доктор»: чат с агентом-диагностом (OpenRouter, инструменты только
    # на чтение). Токен отдельный от панели: эндпоинт читает код проекта и
    # ошибки задач, это чувствительнее, чем просмотр статусов. Пустой — тогда
    # действует dashboard_token.
    doctor_token: str = ""
    # Модель OpenRouter для диагноста. Пустая — берётся openrouter_model (нужна
    # модель с vision и tool calling, например anthropic/claude-sonnet-4.5).
    doctor_model: str = ""
    # Сколько шагов «подумал → посмотрел инструментом» у доктора на один вопрос.
    # Восьми мало: цепочка «ошибки задач → хронология → поиск по коду → чтение
    # файлов → правка → тесты → рестарт → diff» сама по себе длиннее.
    doctor_max_rounds: int = 12
    # True — доктор чинит прямо на сервере (apply_fix → тесты → перезапуск,
    # git-снапшот с откатом). False — только диагностика и патч текстом.
    doctor_allow_write: bool = True

    # Video pipeline selector: "twoshot" = Higgsfield two-shot dialogue (no
    # avatars), "avatar" = legacy Kling/Remotion talking-head lesson.
    pipeline_mode: str = "twoshot"
    # Hard cap on dialogue turns in the two-shot pipeline (safety net so the LLM
    # can't blow up cost/length). 7 = room for a complete short-turn dialogue
    # (each reply ≤~13s = one Speak call, no chunking) through to the closing step.
    twoshot_max_turns: int = 7
    # Two-shot layout: "rev_shot" = single speaker per frame + cross-dissolve on
    # speaker change (shot-reverse-shot); "two_shot" = both in one locked frame.
    twoshot_layout: str = "rev_shot"

    # Image generation — Higgsfield Cloud OR fal.ai. Provider auto-selected
    # by which key is set; if both are set, ``illustrator_provider`` wins.
    illustrator_provider: str = ""  # "fal" | "higgsfield" | "" (auto)

    # Higgsfield (Pro/Studio tiers only — Starter has no API).
    # Format: "{uuid}:{hex64}" combined into single env var.
    higgsfield_api_key: str = ""
    higgsfield_secret: str = ""
    higgsfield_base_url: str = "https://platform.higgsfield.ai"

    # Doitong — ходим не по API (он куцый), а живой сессией браузера по их
    # внутреннему GraphQL. Профиль Chrome хранит логин между запусками.
    doitong_base_url: str = "https://doitong.com"
    doitong_profile_dir: str = ".browser-profile/doitong"
    higgsfield_image_model: str = "bytedance/seedream/v4/text-to-image"

    # fal.ai (pay-as-you-go, no subscription required).
    fal_api_key: str = ""
    fal_image_model: str = "fal-ai/flux-pro/v1.1"

    # --- Replicate: единый провайдер для форматов «история» и «диалог» ---
    replicate_api_token: str = ""
    replicate_image_model: str = "google/nano-banana-pro"
    # Запасная картиночная модель. Nano Banana Pro регулярно уходит в
    # «Service is currently unavailable due to high demand» и держит перегрузку
    # минутами: без запасной один кадр роняет всю сборку.
    replicate_image_fallback: str = "google/nano-banana"
    replicate_video_model: str = "kwaivgi/kling-v2.5-turbo-pro"
    # Липсинк. Модель выбрана замером по ВИЗЕМАМ, а не по описанию: на плане
    # через плечо (07.09.2026, реплика продавца 6 с) губные п/б/м сомкнуты у
    # sync/lipsync-2-pro в 8 случаях из 9, у нативной речи seedance — в 5, у
    # latentsync — в 2 (тот ещё и укорачивает клип). Прежний довод за latentsync
    # был снят на статичной картинке в три четверти и к живому плану не
    # относится. Модели сообщества запускаются по версии — отсюда двоеточие в
    # имени, у официальных моделей его нет.
    replicate_lipsync_model: str = "sync/lipsync-2-pro"
    lipsync_guidance: float = 2.0
    # Сколько раз перезапрашивать при перегрузке провайдера, паузы растут.
    replicate_attempts: int = 5
    # Очередь провайдера бывает длиннее самой генерации.
    replicate_poll_timeout_sec: float = 1800.0
    replicate_negative_prompt: str = (
        "cartoon, anime, 3d render, cgi, illustration, plastic skin, waxy face, "
        "morphing, warping, distorted face, extra fingers, text, watermark, logo, "
        "signage, lettering, camera pan, zoom, cut, scene change"
    )

    # --- Higgsfield через MCP: полный каталог моделей на подписку ---
    # Кто рисует и оживляет: "higgsfield" — подписка, "replicate" — поштучно.
    # При отказе основного провайдера конвейер сам уходит на запасного.
    # Кто рисует и оживляет. Higgsfield основной: клипы идут по подписке,
    # Replicate остаётся поштучным запасным и держит липсинк, которого у
    # Higgsfield нет вовсе (просьба заказчика 16.08).
    media_provider: str = "higgsfield"
    media_fallback: bool = True
    # Токен device flow. Лежит в примонтированном каталоге, чтобы переживать
    # пересборку образа; права 600 ставит сам код.
    higgsfield_token_file: str = "test_output/.hf_tokens.json"
    # Имена моделей в MCP отличаются от старого REST-поля higgsfield_image_model
    # (то — Seedream для Soul), поэтому свои ключи, без пересечений.
    higgsfield_mcp_image_model: str = "nano_banana_pro"
    # Kling 3.0: та же модель, на которой сняты утверждённые ролики, но теперь
    # по подписке, а не поштучно. В обычном каталоге MCP её не видно —
    # находится только поиском по названию (проверено 16.08).
    higgsfield_mcp_video_model: str = "kling3_0"
    # Модель, которая сама говорит нашим голосом (вход audio_references).
    # У Kling такого входа нет вовсе — только кадры.
    higgsfield_speech_model: str = "seedance_2_5"
    # Снимать диалог ДЛИННЫМИ ПЛАНАМИ — столько реплик за клип, сколько держит
    # модель. Стык это не склейка, а пересъём фона со стоп-кадра: модель заново
    # перерисовывает комнату, и потери копятся (замер по DIALOG16 — фон уходит
    # от исходного на 7 уровней после первого стыка и на 16 после второго,
    # фактура стены расплывается, лампы разгораются). Пока потолок был 15
    # секунд, стык на каждую реплику был неизбежен; на 30 секундах короткий
    # диалог снимается одним планом, и причины ухода просто не возникает.
    # Монтаж ПЛАНАМИ вместо одного длинного: реплика снимается с настоящей
    # точки съёмки (через плечо, обратка, общий), остаток уходит на реакцию
    # слушателя и перебивки-детали. Заказчик утвердил формат по образцу
    # `IMG_6394.MP4`; кроп одного кадра он забраковал — камера при кропе не
    # двигается, и каждый рез выходит джамп-катом.
    # Материал лежит в `assets/angles` и `assets/broll`; нет его — молча
    # возвращаемся к длинному плану.
    dialog_montage: bool = True
    # Второй проход по губам поверх снятого плана. Нативная речь seedance даёт
    # «рот открывается-закрывается», но не те слова: заказчик 07.09 — «по рту
    # понятно, что он не те слова говорит». Липсинк-модель рисует губы по самой
    # дорожке, поэтому виземы совпадают со словами, а сдвига нет по построению.
    dialog_lipsync_pass: bool = True
    dialog_long_take: bool = True
    # На сколько секунд голос идёт РАНЬШЕ картинки. Модель начинает двигать
    # губами до звука, и на длинном плане это слышно как отставание озвучки.
    # Подбирается НА СЛУХ: замер связи губ и голоса даёт 0.07 — это шум, и
    # решать по нему нельзя (проверено на четырёх вариантах LESSON05).
    dialog_voice_lead_sec: float = 0.0
    # Разрешение говорящей модели. Режима «pro» у неё нет: только std (высшее
    # качество) и fast (дешевле и хуже) — рычаг качества здесь именно этот.
    # `4k` она принимает; ролик всё равно 1080p, но кадр в цепочку уходит чище,
    # а значит потери не копятся от сцены к сцене.
    higgsfield_speech_resolution: str = "1080p"
    # Режим съёмки. Замер на одном кадре: std даёт резкость 57 (это уровень
    # 400p при честном 1080p в файле) и не списывает кредитов, pro — 107 при
    # мастер-кадре 127, то есть почти исходная детализация, по 17 кредитов за
    # клип. Заказчик выбрал pro: «портится качество» было именно про это.
    higgsfield_video_mode: str = "pro"
    higgsfield_poll_timeout_sec: float = 1800.0
    # Замерено: 10 секунд у cinematic_studio_video_v2 в обычном режиме стоят
    # 10 кредитов, у cinematic_studio_3_0 в 1080p — 100. По этой цифре конвейер
    # считает смету ПЕРЕД стартом и не начинает то, что не сможет доделать.
    # Смета перед стартом. Цифры взяты из журнала списаний, а не из головы:
    #   · «история» — kling3_0 в режиме pro на 10 секунд стоит 17.5, кадр
    #     nano_banana_pro — 2, итого около 20 за план;
    #   · «диалог» — seedance берёт РОВНО 9 кредитов за секунду готового видео.
    # Прежняя общая оценка «12 за клип» занижала диалог вшестеро, и задача
    # падала посреди съёмки уже после оплаты половины сцен.
    story_credits_per_shot: float = 20.0
    dialog_credits_per_second: float = 9.0
    # На скольких кредитах у провайдера срабатывает автопополнение и насколько
    # близко к этой границе имеет смысл дожать баланс. Между «на съёмку не
    # хватает» и «ещё не пора пополнять» есть щель, и задача в ней встаёт
    # намертво: 104 кредита при нужных 200 — снимать нельзя, пополнение молчит,
    # человек ничего не может сделать (задача #42 от 20.08).
    # В КОДЕ выключено (ноль) — включается через CREDITS_AUTOFILL_AT в .env, и
    # только когда в кабинете Higgsfield включён Auto-Refill (Manage Account →
    # Subscription → Credits auto-refill, нужна сохранённая карта). Сюда ставится
    # порог из окна настройки — по докам Higgsfield он у подписок с автопополнением
    # 500. Проверка 20.08 без Auto-Refill: дожатый до 99 баланс так и остался 99,
    # а четыре кредита сгорели впустую — поэтому без настройки в кабинете порог
    # держим нулевым.
    credits_autofill_at: float = 0.0
    credits_autofill_nudge_gap: float = 25.0
    credits_autofill_wait_sec: int = 180
    higgsfield_clip_credits: int = 12
    # Сколько генераций держим одновременно НА ВЕСЬ ВОРКЕР. Подписка Higgsfield
    # Plus разрешает 6 видео и 8 картинок разом; берём с запасом в одну, чтобы
    # ручные прогоны через scripts/gen.py не выбивали задачи из бота.
    media_parallel_videos: int = 5
    media_parallel_images: int = 6

    # Показывать сценарий автору и ждать «снимаем» перед съёмкой. Пауза здесь
    # дешевле, чем полчаса генерации и деньги на ролик не про то (просьба
    # заказчика на созвоне 14.08). False — снимать сразу, как раньше.
    script_review: bool = True
    # Спрашивать уточнения, если задание беспредметное. False — писать сразу.
    clarify_questions: bool = True

    # --- Формат «история»: эстетичная картинка + закадровый голос ---
    # Голос диктора: у Higgsfield/Replicate пресетные голоса, утверждённый
    # живёт только в аккаунте ElevenLabs, поэтому озвучка идёт напрямую.
    # 25.08: клонирован из ролика заказчика Wotx_1.1 «Награды и ключевые
    # клиенты» (был Artem 0BcDz9UPwL3MpsnTeUlO — остался в аккаунте ElevenLabs).
    # 19.09: SjKr3rck4IUb2jrMQdC8 отброшен как «грубый»; закреплён WTO-Anton
    # (TpZlRcB7rTBboAYWa2DC) — calm, friendly, cozy, soft warm. Тестировался на
    # eleven_turbo_v2_5 + seed=42 + stability=0.5.
    # 29.09: заказчик услышал в роликах story_v4/story_boli2 акцент и неверные
    # ударения у WTO-Anton и перевёл формат на Fuad (dWNEQ4rqRY6thcusuDyq) —
    # тот самый голос, что выиграл слуховую сверку разметки 25.09. WTO-Anton
    # остаётся в аккаунте ElevenLabs, вернуть его можно через STORY_VOICE_ID.
    # 30.09: основной диктор — WTO-Mikhail (a2cWmGM4AUuNsHwInFjF) на eleven_v4.
    story_voice_id: str = "a2cWmGM4AUuNsHwInFjF"
    # Kling берёт 5 или 10 секунд; 10 — потолок одного плана.
    story_shot_max_sec: float = 10.0
    story_shot_min_sec: float = 2.5
    # Потолок числа планов. Был 12, и на длинном тексте это ломало ролик:
    # заказчик на «Презентации» (задача 51) увидел пять почти одинаковых
    # рукопожатий подряд в хвосте. Сценарий дал 11 планов на 147 секунд, их не
    # хватило, и разницу конвейер добрал КОПИЯМИ последних планов.
    # Копия стоит ровно столько же, сколько новый план — мы платили за 15
    # генераций и получали 11 идей. Потолок поднят, чтобы на длинный текст
    # хватало РАЗНЫХ планов; дороже от этого не становится.
    story_max_shots: int = 24
    # Слой надписей поверх ролика: номер раздела и цифра из речи (30.09).
    # Пока его не было, числа рисовала сама модель внутри кадра — мелом на
    # доске, от руки в блокноте. Выключается одной переменной, тогда
    # возвращается прежнее требование «напиши цифру в кадре».
    story_titles: bool = True
    # Пусто — берём первый существующий из списка в `montage/titles.py`.
    titles_font: str = ""
    # Знак рубля U+20BD есть в SF Pro и PT Sans. Если на сервере окажется
    # шрифт без него, в кадре будет пустой квадрат — тогда сюда «руб.».
    titles_currency: str = "₽"
    # Затемнение на входе и выходе ролика.
    story_fade_in_sec: float = 0.6
    story_fade_out_sec: float = 1.2

    # --- Формат «диалог»: общий план на двоих + липсинк по голове говорящего ---
    # Вклеивать только рот, а не всю голову: липсинк меняет нижнюю треть лица,
    # а рамка вокруг головы читалась в кадре прямоугольником («квадраты»).
    # Герой говорит сам, без кропа головы и вклейки: модель получает нашу
    # озвучку и ведёт губы под неё. Замер: синхрон 0.42 против 0.38 у связки
    # с липсинком, и целый класс дефектов (квадраты, двоение, промах рамки)
    # становится невозможен. Дороже: 72 кредита за клип против 17.
    dialog_native_speech: bool = True
    dialog_mouth_only: bool = True
    # Заморозка рта молчащему ОТКЛЮЧЕНА. Замер она улучшала (8 попаданий из 8
    # против 7, отрыв говорящего вдвое больше), но картинку ломала: кусок рта
    # берётся из первого кадра, а голова за реплику поворачивается — на лице
    # проступает второй рот и подбородок. Включать только вместе со слежением
    # за головой по кадрам.
    dialog_freeze_listener: bool = False
    # Снимать ли каждую сцену со стоп-кадра предыдущей. ВКЛЮЧЕНО обратно.
    # Со старта от общего мастер-кадра фон отыгрывал одну и ту же петлю заново:
    # замер по DIALOG15 — сходство кадра с мастером падает 0.987 → 0.969 за
    # сцену и на каждом стыке отскакивает к 0.984. Заказчик видит это как
    # «телепортировало на время назад».
    # Прежняя причина отключения — уход цепочки — снята с двух сторон: на
    # говорящей модели камера больше не подъезжает (масштаб 1.000 во всех
    # замеренных точках DIALOG15, раньше герои укрупнялись), а цветовой уход
    # снимает `_seed`, сводящий каждый стартовый кадр к мастеру по каналам.
    dialog_chain_scenes: bool = True
    dialog_max_turns: int = 8
    # Молчащему герою прогоняем свой липсинк с дорожкой тишины. Промтом рот не
    # держится: дубли через раз давали говорящего слушателя. Удваивает цену
    # липсинка, зато снимает лотерею.
    dialog_mute_listener: bool = True
    # Финальная обработка: генеративная картинка приходит перешарпленной — по
    # краям волос и плеч стоит ореол, кожа хрустит. Отрицательный unsharp с
    # МЕЛКИМ радиусом снимает ореол, не разваливая кадр в кашу (большой радиус
    # даёт муть); кривая приглушает пересветы, зерно убирает пластик.
    # Замер на эталоне: резкость 335 → 162. Пустая строка = не обрабатывать.
    # Вторая болезнь кадра — ТЕМНОТА: генеративный лаундж приходит мутным, до
    # трети кадра проваливается в черноту, лица не читаются, глаз напрягается.
    # Лечится подъёмом теней и средних кривой, но НЕ подъёмом яркости целиком:
    # от него чернота становится серой и настроение уходит в молоко.
    # Замер: провал в черноту 28% → 10%, медиана яркости 32 → 47.
    dialog_grade: str = (
        "unsharp=3:3:-1.3:3:3:0,"
        "curves=all='0/0.045 0.25/0.34 0.5/0.60 1/1',"
        "eq=saturation=1.06,"
        "noise=alls=3:allf=t+u"
    )

    # Visual style baked into every prompt — keeps frames cohesive across scenes.
    illustrator_style_anchor: str = (
        "cinematic photography, shallow depth of field, warm tungsten lighting, "
        "premium interior, photorealistic, 16:9 wide composition"
    )

    @property
    def active_illustrator(self) -> str:
        """Returns 'fal', 'higgsfield', or '' if no provider is usable."""
        if self.illustrator_provider in ("fal", "higgsfield"):
            return self.illustrator_provider
        if self.fal_api_key:
            return "fal"
        if self.higgsfield_api_key:
            return "higgsfield"
        return ""

    @property
    def has_illustrator(self) -> bool:
        return bool(self.active_illustrator)

    @property
    def admin_ids(self) -> list[int]:
        if not self.telegram_admin_ids:
            return []
        return [int(x.strip()) for x in self.telegram_admin_ids.split(",") if x.strip()]

    @property
    def results_allowed(self) -> set[str]:
        """Кому видны результаты тестов — по именам, в нижнем регистре.

        Телеграм не различает регистр в именах, а люди пишут их как попало,
        поэтому сравниваем приведёнными к нижнему и без «собачки».
        """
        raw = self.results_viewers.replace(";", ",").replace(" ", ",")
        return {p.strip().lstrip("@").lower() for p in raw.split(",") if p.strip()}

    def may_see_results(self, username: str | None) -> bool:
        """Право смотреть чужие результаты. Без имени в Телеграме — нельзя.

        Список закрытый: заказчик назвал четверых, у остальных команды быть не
        должно. Права администратора здесь НЕ действуют — доступ к успеваемости
        сотрудников и доступ к съёмке роликов это разные вещи.
        """
        allowed = self.results_allowed
        if not allowed:
            return False
        return bool(username) and username.lstrip("@").lower() in allowed


settings = Settings()

logger.remove()
logger.add(
    sys.stderr,
    level=settings.log_level,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{line}</cyan> — <level>{message}</level>",
    colorize=True,
)
