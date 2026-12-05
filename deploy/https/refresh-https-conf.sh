#!/usr/bin/env bash
# ============================================================
# R44: обновление сгенерированного HTTPS-конфига nginx до текущего шаблона.
#
# ИНЦИДЕНТ 05.12 (прод): после R38 («статический SEO-корень на / + SPA /app»)
# nginx-образ клал статику по НОВОЙ схеме, но conf.d/https.conf на сервере —
# ФАЙЛ ГЕНЕРАЦИИ setup-https.sh (sed шаблона на момент go-live, до R38):
# git pull его не обновляет. Итог: https://migplace.ru/ открывал статическую
# страницу, а ВСЕ кнопки (ссылки на /app/…) молча возвращали ту же страницу —
# «войти невозможно, кнопки не работают». default.conf (bind-mount) при этом
# правильный, локально (vite dev на :5173) — тем более.
#
# ЧТО делает скрипт (идемпотентно, сертификат не трогает):
#   1. Берёт домен из существующего conf.d/https.conf (или из $1)
#   2. sed шаблона deploy/nginx/https.conf.disabled → conf.d/https.conf
#      (бэкап старого файла с таймстампом рядом)
#   3. nginx -t внутри контейнера; при ошибке — откат бэкапа
#   4. nginx -s reload (graceful, без разрыва соединений)
#
# КОГДА запускать: после КАЖДОГО git pull, если менялся
# deploy/nginx/https.conf.disabled или deploy/nginx/conf.d/default.conf.
# Дешёвый вариант — просто после каждого деплоя: скрипт идемпотентен.
#
# Запуск (на сервере, из корня проекта):
#   bash deploy/https/refresh-https-conf.sh          # домен — из текущего https.conf
#   bash deploy/https/refresh-https-conf.sh migplace.ru
# ============================================================
set -euo pipefail

# Корень проекта (где docker-compose.prod.yml) — на случай запуска из другого cwd
cd "$(dirname "$0")/../.."

CONF="deploy/nginx/conf.d/https.conf"
TEMPLATE="deploy/nginx/https.conf.disabled"
COMPOSE="docker compose -f docker-compose.prod.yml"

# --- 1. Домен: аргумент > существующий конфиг > отказ ---
DOMAIN="${1:-}"
if [ -z "$DOMAIN" ]; then
    if [ -f "$CONF" ]; then
        # sed вместо grep -oP: -P есть не во всех grep (busybox/alpine)
        DOMAIN="$(sed -n 's/^[[:space:]]*server_name[[:space:]]\+\([^;]\+\);.*/\1/p' "$CONF" | head -1 || true)"
    fi
fi
if [ -z "$DOMAIN" ]; then
    echo "❌ Домен не найден: передайте аргументом — bash deploy/https/refresh-https-conf.sh <домен>"
    exit 1
fi
echo "==> Домен: $DOMAIN"

if [ ! -f "$TEMPLATE" ]; then
    echo "❌ Шаблон $TEMPLATE не найден"
    exit 1
fi

# --- 2. Перегенерация (с бэкапом) ---
if [ -f "$CONF" ]; then
    BACKUP="${CONF}.bak.$(date +%Y%m%d%H%M%S)"
    cp "$CONF" "$BACKUP"
    echo "==> Бэкап старого конфига: $BACKUP"
fi
sed "s/__DOMAIN__/$DOMAIN/g" "$TEMPLATE" > "$CONF"
echo "==> $CONF перегенерирован из текущего шаблона"

# --- 3. Валидация (при ошибке — откат) ---
if ! $COMPOSE exec -T nginx nginx -t; then
    echo "❌ nginx -t не прошёл — откат конфига"
    [ -n "${BACKUP:-}" ] && cp "$BACKUP" "$CONF"
    exit 1
fi

# --- 4. Graceful reload ---
$COMPOSE exec -T nginx nginx -s reload
echo "==> nginx перезагружен (graceful)"

echo
echo "Готово. Проверка после инцидента R44:"
echo "  curl -fsI https://$DOMAIN/app/  | head -1   # ожидаем: HTTP/2 200 (SPA)"
echo "  curl -fsI https://$DOMAIN/pricing | head -1 # ожидаем: HTTP/2 200 (SEO-страница)"
echo "  curl -fs  https://$DOMAIN/api/health        # ожидаем: ok"
echo
echo "В браузере: https://$DOMAIN/ — SEO-лендинг, кнопки ведут в /app/ (живой вход)."
