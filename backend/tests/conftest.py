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
