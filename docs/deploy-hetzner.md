# Деплой kontent-zavod на Hetzner Cloud

Полный runbook: от заказа сервера до запущенного стека.

- **Сервер:** Hetzner Cloud **CPX41** — 8 vCPU (AMD) / 16 ГБ RAM / 240 ГБ NVMe, ~€30/$33-мес
- **ОС:** Ubuntu 24.04 LTS
- **Бот:** long-polling (без домена и входящих веб-портов)
- **Стек:** Postgres + Redis + MinIO + app(бот) + worker(arq/ffmpeg) + Remotion — всё в Docker

---

## Часть 1. Заказ сервера (выполняет владелец аккаунта)

### 1.1. Регистрация
1. Регистрация: <https://accounts.hetzner.com/signUp> — email + пароль.
2. Подтвердить email по ссылке из письма.
3. ⚠️ Верификация аккаунта: для новых аккаунтов Hetzner может запросить привязку карты/PayPal и иногда фото документа. Занимает от минут до нескольких часов — заложить время.
   - Карта РФ часто не проходит → использовать **PayPal**. Крипту Hetzner **не** принимает.

### 1.2. Проект
1. Открыть **Cloud Console** (именно Cloud, не Robot): <https://console.hetzner.cloud/>
2. **New Project** → имя `kontent-zavod` → открыть.

### 1.3. SSH-ключ (добавить заранее)
**Security → SSH Keys → Add SSH Key**, вставить публичный ключ:
```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOnWBc7OXoU6VFsbfKVvkKO3E6bgbdtALmugVkZ+wy6Q radomir@vpn2o
```
Гайд: <https://docs.hetzner.com/cloud/servers/getting-started/connecting-to-the-server>

### 1.4. Создание сервера
**Add Server** в проекте:
| Параметр | Значение |
|---|---|
| Location | Falkenstein / Nuremberg (DE) или Helsinki (FI) |
| Image | **Ubuntu 24.04** |
| Type | вкладка **Shared vCPU (x86/AMD)** → **CPX41** |
| Networking | IPv4 + IPv6 (по умолчанию) |
| SSH keys | ✅ отметить свой ключ (иначе SSH не пустит) |
| Backups | ✅ Enable (+20% ≈ €6, рекомендуется) |
| Name | `kz-prod-01` |

→ **Create & Buy now**.
Гайд: <https://docs.hetzner.com/cloud/servers/getting-started/creating-a-server>

### 1.5. Проверка
- Дождаться зелёного статуса (~30 сек), скопировать **Public IPv4** со страницы сервера.
- Проверить вход с локальной машины:
  ```bash
  ssh root@<IP>
  ```
- **Передать IP исполнителю деплоя.**

---

## Часть 2. Деплой стека (выполняется по IP)

> Артефакты уже в репозитории: `deploy/bootstrap.sh`, `docker-compose.prod.yml`.

### 2.1. Hardening + Docker (на свежем сервере)
С локальной машины, из корня репозитория:
```bash
ssh root@<IP> 'bash -s' < deploy/bootstrap.sh
```
Скрипт: создаёт не-root пользователя `deploy` с SSH-ключом, отключает root/парольный вход, поднимает **ufw (только SSH)**, fail2ban, авто-апдейты, 8 ГБ swap, ставит Docker + compose.

После — переподключиться уже под `deploy`:
```bash
ssh deploy@<IP>
```

### 2.2. Доставка кода
На сервере (под `deploy`):
```bash
git clone <repo-url> kontent-zavod && cd kontent-zavod
# либо, если без git-доступа, скопировать с локали:
#   rsync -az --exclude .venv --exclude test_output ./ deploy@<IP>:~/kontent-zavod/
```

### 2.3. Секреты `.env`
Создать `.env` на сервере. ⚠️ Важные моменты:
- **Higgsfield:** ключ в репозиторном `.env` мёртвый (401). Рабочий — в `.mcp.json` (`HF_API_KEY`/`HF_SECRET`, аккаунт `05901e10-…`). На аккаунте могли закончиться кредиты — проверить баланс.
- Сменить дефолтные `POSTGRES_PASSWORD` (`kz`) и `MINIO_ROOT_PASSWORD` (`minioadmin`) на сгенерированные:
  ```bash
  openssl rand -hex 24   # для каждого пароля
  ```
- Заполнить токены: Telegram, ElevenLabs, OpenRouter, HeyGen.

### 2.4. Запуск
```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```
`docker-compose.prod.yml` гарантирует, что Postgres/Redis/MinIO **не** торчат в интернет (только внутренняя docker-сеть + 127.0.0.1 для SSH-туннеля).

### 2.5. Миграции БД
```bash
docker compose exec app alembic upgrade head
```

### 2.6. Проверка
```bash
docker compose ps                  # все сервисы healthy/running
docker compose logs -f app         # бот поднялся, polling идёт
docker compose logs -f worker      # arq-воркер подключился к Redis
```
Отправить боту тестовую команду в Telegram → убедиться, что отвечает и задачи в очереди обрабатываются.

---

## Доступ к админкам (через SSH-туннель, без публичных портов)
```bash
# MinIO console
ssh -L 9001:127.0.0.1:9001 deploy@<IP>    # затем http://localhost:9001
# Postgres
ssh -L 5432:127.0.0.1:5432 deploy@<IP>
```

## Полезное
- Цены/тарифы: <https://www.hetzner.com/cloud>
- Биллинг почасовой с месячным потолком — можно поднять сервер для теста и удалить, заплатив центы.
- Для 24/7 рендера на 100% CPU без риска троттлинга — выделенная линейка **CCX** (дороже).
