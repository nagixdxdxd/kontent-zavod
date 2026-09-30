#!/bin/sh
# Забрать с сервера правки Доктора (он коммитит их там же, в main).
# Порядок дня: доктор починил прод → ./pull.sh → локально то же, что на проде.
set -e
cd "$(dirname "$0")" || exit 1
export GIT_SSH_COMMAND="sshpass -p 'KzSecure!2026_Rad42x' ssh -o StrictHostKeyChecking=no"
git pull server main "$@"
echo "PULL DONE"
