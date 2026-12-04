# Чек-лист перехода на HTTPS (С-4 постмортема ревью 03.12)

Пошаговый список перевода продакшена с HTTP на HTTPS. Порядок важен:
пропуск любого пункта либо ломает прод (сертификат/куки), либо тихо
понижает защиту (mixed content, непроксируемые заголовки).

## 1. Домен и DNS

- [ ] Домен куплен, A-запись `<домен> → <IP сервера>` создана у регистратора.
- [ ] `getent hosts <домен>` с сервера возвращает IP этого сервера.
- [ ] Порт 80 открыт извне (ACME-challenge идёт по HTTP — без него
      сертификат не выпустить и не продлить).

## 2. Сертификат

- [ ] Запуск из корня проекта:
      `bash deploy/https/setup-https.sh <домен> admin@<домен>`
      (выпускает сертификат, кладёт `deploy/nginx/conf.d/https.conf`,
      проверяет конфиг и делает reload).
- [ ] `docker compose -f docker-compose.prod.yml exec nginx ls /etc/letsencrypt/live/<домен>/`
      — есть `fullchain.pem`, `privkey.pem`, `chain.pem`.
- [ ] Продление работает само: контейнер `certbot` каждые 12 ч зовёт
      `certbot renew` (С-5: nginx раз в 12 ч делает graceful reload и
      подхватывает обновлённые файлы).
- [ ] `docker compose -f docker-compose.prod.yml logs certbot | tail` —
      нет ошибок renewal.

## 3. Конфигурация приложения (.env на сервере)

- [ ] `COOKIE_SECURE=true` — куки только по HTTPS (иначе токен-кука
      перестанет ставиться после включения HTTPS у части браузеров или,
      наоборот, продолжит уходить по HTTP — зависит от Strict-Transport).
- [ ] `CORS_ORIGINS=https://<домен>` (http://localhost… можно оставить
      для локальной разработки фронта, но прод-домен должен быть https).
- [ ] `ENVIRONMENT=production` (как и раньше: без него приложение не
      стартует с dev-секретами — сетевой гейт Round 35).
- [ ] Перезапуск: `docker compose -f docker-compose.prod.yml up -d backend`.

## 4. Проверка после переключения

- [ ] `curl -I https://<домен>/` — 200, есть
      `Strict-Transport-Security` (HSTS ставит https.conf).
- [ ] `curl -I http://<домен>/` — 301 на https (кроме ACME-пути
      `/.well-known/acme-challenge/` — он обязан остаться на 80-м).
- [ ] Логин работает, кука `access_token` ставится и живёт после
      перезагрузки страницы.
- [ ] Оригиналы фото отдаются: `curl -I https://<домен>/media/<файл>.jpg`
      с куку сессии — 200 (В-2).
- [ ] Консоль браузера чистая: нет mixed content и CSP-нарушений
      (заголовки — в `deploy/nginx/conf.d/security-headers.inc`).
- [ ] `docker compose -f docker-compose.prod.yml exec nginx nginx -t` —
      конфиг валиден.

## 5. Если что-то пошло не так

- Откат HTTPS-конфига: `rm deploy/nginx/conf.d/https.conf && docker compose -f docker-compose.prod.yml exec nginx nginx -s reload`.
- HSTS кэшируется браузером на год: если после включения HTTPS есть
  сомнения в стабильности — закомментируйте строку
  `Strict-Transport-Security` в `deploy/nginx/conf.d/https.conf`
  (пока браузеры не «запомнили» домен как https-only) и сделайте reload.
