#!/bin/sh
# Деплой через git: репозиторий на сервере — та же живая копия
# (receive.denyCurrentBranch=updateInstead), push обновляет файлы на месте.
# Правки Доктора приезжают обратно через ./pull.sh — rsync-затирания больше нет.
#
# .env ездит отдельным rsync: секреты в git не кладём никогда.
set -e
cd "$(dirname "$0")" || exit 1

REMOTE=server
APP_DIR=/home/gnomeuser/kontent-zavod
# Парольная auth на сервере; чтобы git не вис на интерактивном запросе,
# пароль подставляет sshpass через GIT_SSH_COMMAND.
# ВНИМАНИЕ: в переменной $SSH кавычки вокруг пароля НЕ ставить — при раскрытии
# переменной шелл их не перепарсивает, и sshpass получает пароль с кавычками.
export GIT_SSH_COMMAND="sshpass -p 'KzSecure!2026_Rad42x' ssh -o StrictHostKeyChecking=no"
SSH="sshpass -p KzSecure!2026_Rad42x ssh -o StrictHostKeyChecking=no gnomeuser@213.155.9.191"

echo ">>> .env на сервер (отдельно от git)"
# --itemize-changes: узнаём, реально ли .env поменялся. Правка .env требует
# ПЕРЕСОЗДАНИЯ контейнера (docker compose up -d): env_file читается при
# создании, restart её не подхватывает.
ENV_CHANGED=$(sshpass -p 'KzSecure!2026_Rad42x' rsync -az --itemize-changes \
  -e "ssh -o StrictHostKeyChecking=no" \
  .env "gnomeuser@213.155.9.191:$APP_DIR/.env")

BEFORE=$(git ls-remote "$REMOTE" refs/heads/main | awk '{print $1}')
echo ">>> git push $REMOTE main (было: ${BEFORE:-первый пуш})"
if ! git push "$REMOTE" main; then
  echo "!!! push отклонён. Похоже, Доктор коммитил на сервере — сначала ./pull.sh"
  exit 1
fi

if [ -z "$BEFORE" ]; then
  CHANGED="app/"
else
  CHANGED=$(git diff --name-only "$BEFORE"..HEAD)
fi

# Пересборка — при смене зависимостей/образа; пересоздание (up -d) — при
# правках .env, потому что env_file читается только при создании контейнера,
# а restart её не видит. Пересоздание при этом подхватывает и код: исходники
# примонтированы volume'ом. Голый restart — только когда тронут исключительно
# код (.py/миграции), и он мягче для идущих задач воркера.
if echo "$CHANGED" | grep -qE '^(pyproject\.toml|Dockerfile|docker-compose.*\.yml)$'; then
  echo ">>> изменилась сборка — пересобираю app и worker"
  $SSH "cd $APP_DIR && nohup docker compose up -d --build app worker > /tmp/kz_build.log 2>&1 &"
elif [ -n "$ENV_CHANGED" ]; then
  # --force-recreate: compose не считает env_file частью конфиг-хэша и без
  # флага отвечает «Running» ничего не пересоздав — env остаётся старым.
  echo ">>> изменился .env — пересоздаю app и worker (env читается при создании; код едет тем же каталогом)"
  $SSH "cd $APP_DIR && docker compose up -d --force-recreate app worker"
elif echo "$CHANGED" | grep -qE '^app/.*\.py$|^alembic/'; then
  echo ">>> код изменился — рестарт app и worker"
  $SSH "cd $APP_DIR && docker compose restart app worker"
else
  echo ">>> python-код не менялся — рестарт не нужен"
fi
echo "PUSH DONE"
