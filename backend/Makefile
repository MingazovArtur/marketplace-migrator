# Частые команды разработки (backend)
# Полная инструкция: ../docs/engineering.md

.PHONY: test test-unit test-e2e deps-test lint lint-full format run

# Всё сразу (юнит + E2E на SQLite). Работает и одной инвокацией: e2e-
# каталог собирается первым и до импорта приложения переключает
# DATABASE_URL на временный SQLite-файл
test:
	python -m pytest

# Только юнит-тесты (чистые функции и стабы, без БД/сети)
test-unit:
	python -m pytest tests --ignore=tests/e2e

# Только E2E: полное приложение (TestClient + файл SQLite + eager-Celery),
# покрывает пользовательские сценарии — пользователи, товары, импорт/экспорт,
# спеки/шаблоны, миграция (Round 39)
test-e2e:
	python -m pytest tests/e2e

# Зависимости ТОЛЬКО для тестов (Round 39b): без Postgres-драйверов
# (psycopg2-binary, asyncpg) — юнит-тесты идут на стабах с sqlite-URL,
# E2E на sqlite+aiosqlite. Удобно там, где драйверы Postgres не
# собираются (Windows, свежие Python). Полное дев-окружение:
# pip install -r requirements.txt -r requirements-dev.txt
deps-test:
	pip install -r requirements-test.txt

# CI-гейт: полный набор правил проекта (pyproject.toml), синхронизировано
# с .github/workflows/ci.yml. До Round 34 гейт был только E9,F63,F7,F82 —
# стилевой долг закрыт в Round 21 (447 → 0), см. docs/engineering.md
lint:
	ruff check .

# Историческое имя (полный набор): с Round 34 то же, что make lint.
# Оставлено для совместимости с документацией и привычками.
lint-full: lint

# Авто-форматирование
format:
	black .
	ruff check --fix .

# Локальный запуск API (нужны .env с БД/Redis)
run:
	uvicorn main:app --reload --host 0.0.0.0 --port 8000

# R58 (бэклог аудита R56 §7): лок зависимостей.
# requirements.in — исходник (редактируется руками), requirements.txt —
# ГЕНЕРИРУЕТСЯ (полный граф, точные пины) и коммитится рядом. Команда
# доступна и с pip-tools (pip-compile), и с uv — берётся та, что найдётся.
lock:
	@command -v uv >/dev/null 2>&1 \
		&& uv pip compile --generate-hashes --strip-extras -o requirements.txt requirements.in \
		|| pip-compile --generate-hashes --strip-extras -o requirements.txt requirements.in
