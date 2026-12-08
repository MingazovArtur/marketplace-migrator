"""Общие настройки тестов backend.

Запуск из корня репозитория:  pytest backend/tests
Запуск из backend/:           pytest tests

conftest ДО импорта модулей приложения выставляет минимальное окружение,
чтобы тесты не требовали реальную БД/Redis (используются только чистые
функции, стабы и monkeypatch).
"""

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Окружение для тестов — задаём ЖЁСТКО (не setdefault), чтобы тесты не зависели
# от случайных переменных машины разработителя/CI
#
# Round 39b: был postgresql+psycopg2://… — юнит-тесты к БД не ходят (только
# чистые функции и стабы), но database/session.py при импорте создаёт ДВА
# движка, и postgres-URL требовал установленного psycopg2 (SQLAlchemy грузит
# драйвер сразу, не лениво). На машинах без Postgres-драйверов (локальная
# разработка, requirements-test.txt) это валило ВСЮ коллекцию юнит-тестов с
# ModuleNotFoundError. SQLite-файл во временном каталоге импортируется без
# внешних драйверов (sync — sqlite3 из stdlib, async — aiosqlite) и по
# поведению эквивалентен: к БД никто не подключается. Кросс-платформенно
# (tempfile.gettempdir() — /tmp на Linux, %TEMP% на Windows).
_UNIT_DB = Path(tempfile.gettempdir()) / "mm-unit-tests.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_UNIT_DB}"
os.environ["SECRET_KEY"] = "test-secret-key-for-ci-only"
os.environ["ENVIRONMENT"] = "test"

# Патч 0061: домены деплоя не должны утекать из .env машины разработчика
# в юнит-тесты. Settings читает env_file=(".env", "../.env") — после
# HTTPS go-live в .env появились PUBLIC_URL/APP_DOMAIN/CORS_ORIGINS с
# публичным доменом, и is_local_deployment() на «чистых» Settings(...)
# переставал считать стенд локальным: падали R54-тесты авто-режима
# COOKIE_SECURE (ожидается предупреждение про «локальном стенде», приходило
# — про публичный http-домен) и классификация LAN-адресов. Хард-сет
# значений РАВНЫХ дефолтам кода делает тесты детерминированными на любой
# машине (приоритет pydantic-settings: kwargs теста > os.environ > .env —
# тесты, задающие домены явно, по-прежнему побеждают).
os.environ["PUBLIC_URL"] = "http://localhost:5173"  # = дефолт Settings
os.environ["APP_DOMAIN"] = ""  # = дефолт (пусто → адрес не участвует)
os.environ["CORS_ORIGINS"] = ""  # = дефолт (парсер даёт [])
os.environ["COOKIE_SECURE"] = ""  # = дефолт (пусто → None → авто-режим)
# JWT_SECRET из корневого .env (docker compose) подменял SECRET_KEY в тестах
# с DEV-фолбэком (валидатор: SECRET_KEY==DEV_SECRET_FALLBACK and JWT_SECRET)
# и ломал два гейт-теста в test_config_guard.py
os.environ["JWT_SECRET"] = ""  # = дефолт
