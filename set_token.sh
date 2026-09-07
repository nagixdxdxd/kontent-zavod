#!/bin/sh
# Usage: sh set_token.sh   (it will ask you to paste the token)
# Updates TELEGRAM_BOT_TOKEN in the server .env and restarts the bot.
printf "Вставь новый токен и нажми Enter: "
read TOK
[ -z "$TOK" ] && { echo "ERROR: пустой токен"; exit 1; }
sshpass -p 'Admin12345' ssh -o StrictHostKeyChecking=no gnomeuser@213.155.9.191 \
  "cd /home/gnomeuser/kontent-zavod && sed -i.bak 's#^TELEGRAM_BOT_TOKEN=.*#TELEGRAM_BOT_TOKEN=${TOK}#' .env && echo 'token lines:' \$(grep -c '^TELEGRAM_BOT_TOKEN=' .env) && docker compose -p kontent-zavod restart app worker && echo TOKEN_UPDATED"
