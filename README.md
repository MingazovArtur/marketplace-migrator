# Marketplace Migrator

Перенос товарных карточек между маркетплейсами (Ozon, Wildberries, Яндекс Маркет,
Магнит Маркет) через Excel-шаблоны: импорт из любого источника → нормализация →
маппинг категорий → готовые XLSX по официальным эталонам площадок.

[![CI](https://github.com/MingazovArtur/marketplace-migrator/actions/workflows/ci.yml/badge.svg)](https://github.com/MingazovArtur/marketplace-migrator/actions/workflows/ci.yml)
[![CodeQL](https://github.com/MingazovArtur/marketplace-migrator/actions/workflows/codeql.yml/badge.svg)](https://github.com/MingazovArtur/marketplace-migrator/actions/workflows/codeql.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

## Быстрый старт (Docker, весь стек)

> Файл `docker-compose.yml` — DEV-ONLY конфигурация: фронт-дев-сервер
> слушает 0.0.0.0 и проксирует /api на backend сам (модель доверия —
> комментарий в `frontend/vite.config.js`), поэтому запускать его имеет
> смысл только на доверенной машине/сети. Прод — отдельный
> [docker-compose.prod.yml](docker-compose.prod.yml) за nginx.

```bash
git clone https://github.com/MingazovArtur/marketplace-migrator.git
cd marketplace-migrator
cp .env.example .env        # заполнить секреты (CHANGE_ME -> сгенерировать)
docker compose up --build   # API: localhost:8000 (swagger: /docs), фронт: localhost:5173
```

Обязательный минимум в `.env` (compose без них не стартует — fail-fast,
дефолтных паролей с R35 нет): `POSTGRES_PASSWORD` (пароль БД, тот же —
в `DATABASE_URL`) и `SECRET_KEY`/`JWT_SECRET`. Миграции БД выполняет
отдельный one-shot сервис `migrate`, права на volume'ы и каталоги данных
(bind-mount `./backend`) готовит one-shot сервис `volumes_fix` — оба
стартуют при `docker compose up` до приложений (см. docker-compose.yml
и docs/engineering.md §13).

Прод-конфигурация (nginx, 8 сервисов, HTTPS): [docker-compose.prod.yml](docker-compose.prod.yml)
+ [deploy/](deploy/) (nginx-конфиги, HTTPS одной командой, бэкапы БД).
Разработка и тесты (без Docker): [docs/engineering.md](docs/engineering.md).

**Деплой на прод (после git pull):** `docker compose -f docker-compose.prod.yml up -d --build`
и — если менялись nginx-конфиги (deploy/nginx/**) — перегенерировать
серверный `conf.d/https.conf` из шаблона: `bash deploy/https/refresh-https-conf.sh`.
Это файл генерации setup-https.sh: git pull его НЕ обновляет, и после R38
устаревшая копия ломала весь /app/ (инцидент 05.12 — детали в
[docs/engineering.md §14](docs/engineering.md)).

---

## 1. Идея и смысл проекта

**Marketplace Migrator** — это SaaS-платформа для селлеров маркетплейсов, которая автоматизирует процесс переноса товарных карточек между различными площадками (Ozon, Wildberries, Яндекс Маркет, Магнит Маркет).

**Проблема, которую решает проект:**
Селлеры, работающие на нескольких маркетплейсах одновременно, сталкиваются с необходимостью вручную адаптировать карточки товаров под требования каждой площадки. Разные форматы файлов, разные категории, разные обязательные атрибуты (ТН ВЭД, НДС, габариты упаковки), разные шаблоны XLSX — всё это приводит к огромным временным затратам и ошибкам при загрузке товаров.

**Решение:**
Платформа импортирует товары из любого источника (файл Excel/CSV, API-ключ площадки, YML-фид), нормализует данные, позволяет настроить маппинг категорий между площадками, автоматически подбирает коды ТН ВЭД и формирует готовые XLSX-файлы по официальным эталонным шаблонам маркетплейсов.

**Публичное демо (Round 40–41):** гость загружает свою выгрузку на `/app/demo`
без регистрации (≤5 МБ, ≤50 строк) — сервис показывает сводку переноса,
issue-чипы и карточки «было → станет»; после регистрации из гейта товары
демо автоматически переносятся в аккаунт (идемпотентный claim). Воронка
(загрузка → превью → гейт → перенос) видна в админке.

**SEO-контур (Round 38+):** статический маркетинг-корень на `/` (21
индексируемая страница: направления переносов, шаблоны, ошибки загрузки,
тарифы, legal) + SPA под `/app/` (noindex). Таблицы обязательных полей
площадок генерируются из снапшотов спеков (`backend/tools/dump_seo_attrs.py`),
легаси-хэш-ссылки редиректятся артефактом `legacy-redirect.js`.

---

## 2. Технологический стек

### Backend
- **FastAPI (0.115+)** — основной асинхронный фреймворк API
- **SQLAlchemy 2.1** — ORM для работы с БД
- **PostgreSQL 15** — основная реляционная база данных (SQLite fallback для локальной разработки)
- **Redis 7** — кэширование справочников/спеков, хранение лимитов/банов и брокер задач
- **Celery 5** — фоновые задачи (миграции, загрузка спеков Ozon, скачивание фото)
- **Alembic** — управление миграциями схемы БД
- **OpenPyXL** — парсинг и генерация XLSX/CSV со сложным форматированием и валидацией ячеек (`DataValidation`); парсеры на чистом openpyxl, без pandas
- **SlowAPI** — rate limiting и автоблокировка нарушителей
- **Pydantic v2 + pydantic-settings** — валидация схем и конфигурация окружения
- **bcrypt + python-jose** — хэширование паролей и JWT-аутентификация

### Frontend
- **React 19** + **Vite** — клиентское SPA-приложение
- **Custom Hooks** — управление состоянием (`useAuth`, `useProducts`, `useMigration`, `useDebouncedValue`)
- **CSS Variables** — адаптивная дизайн-система с поддержкой тёмной и светлой тем
- **react-router-dom (BrowserRouter)** — SPA под `/app` (в проде basename `/app`, в dev `/`): корень сайта — индексируемый статический маркетинг (генератор `frontend/tools/seo`, выход `dist-seo`), честный 404 вне `/app`; легаси-хэш-ссылки редиректятся скриптом из `redirect-map.json`

### Инфраструктура
- **Docker + Docker Compose** — изолированная конфигурация для `dev` и `prod` (в проде — лимиты памяти и CPU)
- **Nginx** — reverse proxy, раздача статики/медиа, сжатие gzip и rate-limiting на уровне периметра
- **Certbot** — автоматический выпуск и обновление SSL-сертификатов Let's Encrypt

---

## 3. Архитектура

```text
┌─────────────────────────────────────────────────────────────┐
│  Nginx (порт 80/443)                                        │
│  ├── /api/*   → backend:8000 (FastAPI)                      │
│  ├── /media/* → backend:8000 (авторизованная раздача фото)  │
│  ├── /app/*   → frontend (React SPA, noindex, catch-all)    │
│  └── /*       → статический маркетинг (dist-seo, 404)       │
└───────────────┬───────────────────────────┬─────────────────┘
                │                           │
                ▼                           ▼
       ┌───────────────┐           ┌──────────────────┐
       │   Frontend    │           │     Backend      │
       │  (React 19)   │◄─────────►│    (FastAPI)     │
       └───────────────┘           └────────┬─────────┘
                                            │
                ┌───────────────────────────┼───────────────────────────┐
                │                           │                           │
                ▼                           ▼                           ▼
       ┌───────────────┐           ┌───────────────┐           ┌──────────────────┐
       │  PostgreSQL   │           │     Redis     │           │      Celery      │
       │ (основная БД) │           │ (кэш / брокер)│           │ (фоновые задачи) │
       └───────────────┘           └───────────────┘           └──────────────────┘
---

## 4. Разработка (инженерные основы)

Тесты, линтеры, CI, pre-commit, структура пакетов и гигиена репозитория —
в **[docs/engineering.md](docs/engineering.md)**.

Быстрый старт:

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
make test    # pytest — не требует БД/Redis
make lint    # CI-гейт (ruff, критические правила)
```

CI (GitHub Actions) на каждый push/PR: линт+тесты backend, линт+сборка
frontend, сборка Docker-образов. Пакетная структура: `tasks/`,
`database/repository/`, `services/xlsx_generator/` (публичные API импортов
сохранены).
