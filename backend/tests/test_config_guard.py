"""Тесты гейтов конфига: плейсхолдеры CHANGE_ME, сверка паролей БД (R-35)
и прод-гейты безопасности SECRET_KEY/COOKIE_SECURE (R44 → R50 → R54).

R50: гейты "прод без SECRET_KEY" и "прод без COOKIE_SECURE" переехали из
model_validator Settings в ensure_production_security() — её вызывает только
main.py. Причина: Settings импортируют alembic (one-shot сервис migrate) и
celery-воркеры; HTTP-флаги не должны блокировать миграции БД.

R54: COOKIE_SECURE стал tri-state (None = авто-режим). Гейт больше не
роняет старт вслепую: не заданный флаг выводится из контекста деплоя
(https-домен → Secure включён; localhost/LAN → выключен с предупреждением).
Отказ старта остался только для явного false при https-домене (R44/F3).

Стиль проекта: чистые юнит-тесты — Settings собирается с явными kwargs
поверх тестового окружения из conftest (env > .env > дефолты < kwargs).
"""

import logging
from pathlib import Path

import pytest

from core.config import DEV_SECRET_FALLBACK, Settings, ensure_production_security

MAIN_PY = Path(__file__).resolve().parent.parent / "main.py"


# ---------------------------------------------------------------------------
# Плейсхолдеры CHANGE_ME — остаются в model_validator (гейтят все процессы:
# с CHANGE_ME не работает даже коннект alembic к БД)
# ---------------------------------------------------------------------------

def test_change_me_jwt_secret_in_production_raises():
    """Скопированный как есть .env.example не стартует в production."""
    with pytest.raises(ValueError, match="CHANGE_ME"):
        Settings(
            ENVIRONMENT="production",
            JWT_SECRET="CHANGE_ME__python_-c_x",
            COOKIE_SECURE=True,
        )


def test_change_me_database_url_in_production_raises():
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+psycopg2://u:CHANGE_ME@db:5432/x",
            COOKIE_SECURE=True,
        )


def test_change_me_admin_password_in_production_raises():
    with pytest.raises(ValueError, match="ADMIN_PASSWORD"):
        Settings(
            ENVIRONMENT="production",
            ADMIN_PASSWORD="CHANGE_ME__x",
            COOKIE_SECURE=True,
        )


def test_change_me_in_dev_only_warns(caplog):
    """Вне production плейсхолдеры — предупреждение, а не отказ запуска."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        Settings(ENVIRONMENT="development", JWT_SECRET="CHANGE_ME__x")
    assert "CHANGE_ME" in caplog.text
    assert "JWT_SECRET" in caplog.text


def test_clean_config_has_no_placeholder_warnings(caplog):
    with caplog.at_level(logging.WARNING, logger="core.config"):
        Settings(
            ENVIRONMENT="development",
            JWT_SECRET="real-secret-token-hex-32-bytes",
            DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
            POSTGRES_PASSWORD="realpass",
        )
    assert "CHANGE_ME" not in caplog.text


def test_password_mismatch_warns(caplog):
    """Пароль в DATABASE_URL != POSTGRES_PASSWORD — предупреждение о runtime-отказе."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        Settings(
            ENVIRONMENT="development",
            JWT_SECRET="real-secret",
            DATABASE_URL="postgresql+psycopg2://u:p1@db:5432/x",
            POSTGRES_PASSWORD="p2",
        )
    assert "POSTGRES_PASSWORD" in caplog.text
    assert "CHANGE_ME" not in caplog.text


def test_matching_passwords_no_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="core.config"):
        Settings(
            ENVIRONMENT="development",
            JWT_SECRET="real-secret",
            DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
            POSTGRES_PASSWORD="realpass",
        )
    assert "POSTGRES_PASSWORD" not in caplog.text


# ---------------------------------------------------------------------------
# R50: миграции/celery НЕ блокируются HTTP-гейтами прода
# ---------------------------------------------------------------------------

def test_production_settings_constructible_without_cookie_secure():
    """R50 (главный фикс): ENVIRONMENT=production без COOKIE_SECURE больше не
    валит Settings при импорте — первым его импортирует alembic в one-shot
    сервисе migrate, и весь стек не поднимался из-за флага HTTP-кук.

    R54: в production None сохраняется до ensure_production_security() —
    только точка входа HTTP-приложения знает, локальный это стенд или
    публичный домен."""
    settings = Settings(
        ENVIRONMENT="production",
        JWT_SECRET="real-secret-token-hex-32-bytes",
        DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
        POSTGRES_PASSWORD="realpass",
    )
    assert settings.COOKIE_SECURE is None  # авто-режим: резолвится на старте main.py


def test_production_settings_constructible_with_dev_secret():
    """R50: прод с DEV-секретом тоже собирается как объект (воркерам/миграциям
    JWT не нужен) — отказ происходит только при старте HTTP-приложения."""
    settings = Settings(
        ENVIRONMENT="production",
        SECRET_KEY=DEV_SECRET_FALLBACK,
        DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
        POSTGRES_PASSWORD="realpass",
        COOKIE_SECURE=True,
    )
    assert settings.SECRET_KEY == DEV_SECRET_FALLBACK


# ---------------------------------------------------------------------------
# R44 → R50: fail-fast гейты прода — ensure_production_security()
# ---------------------------------------------------------------------------

def test_production_dev_secret_fails_fast_on_app_start():
    settings = Settings(
        ENVIRONMENT="production",
        SECRET_KEY=DEV_SECRET_FALLBACK,
        DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
        POSTGRES_PASSWORD="realpass",
        COOKIE_SECURE=True,
    )
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        ensure_production_security(settings)


def test_production_with_cookie_secure_passes_gate():
    """Полный прод-набор проходит и валидатор, и гейт старта приложения."""
    settings = Settings(
        ENVIRONMENT="production",
        JWT_SECRET="real-secret-token-hex-32-bytes",
        DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
        POSTGRES_PASSWORD="realpass",
        # R58: Redis ACL — гейт требует пароль в проде наравне с SECRET_KEY
        REDIS_PASSWORD="redis-acl-password",
        COOKIE_SECURE=True,
    )
    assert settings.COOKIE_SECURE is True
    ensure_production_security(settings)  # не поднимает исключений


# ---------------------------------------------------------------------------
# R58: Redis ACL (бэклог аудита R56 §4.5)
# ---------------------------------------------------------------------------

def test_production_without_redis_password_fails_gate():
    """Прод без REDIS_PASSWORD — отказ старта: компрометация соседнего
    контейнера внутренней сети не должна открывать брокер целиком."""
    settings = Settings(
        ENVIRONMENT="production",
        JWT_SECRET="real-secret-token-hex-32-bytes",
        DATABASE_URL="postgresql+psycopg2://u:realpass@db:5432/x",
        POSTGRES_PASSWORD="realpass",
        COOKIE_SECURE=True,
    )
    with pytest.raises(RuntimeError, match="REDIS_PASSWORD"):
        ensure_production_security(settings)


def test_inject_redis_password_variants():
    """Инъекция :password@ в redis://-URL (R58)."""
    from core.config import _inject_redis_password as inj

    # пустой пароль / пустой URL — как есть
    assert inj("redis://redis:6379/0", "") == "redis://redis:6379/0"
    assert inj("", "pw") == ""
    # пароль подставляется после схемы
    assert inj("redis://redis:6379/0", "s3cr3t") == "redis://:s3cr3t@redis:6379/0"
    # спецсимволы кодируются — URL остаётся валидным
    assert inj("redis://redis:6379/0", "p@ss:w/1") == "redis://:p%40ss%3Aw%2F1@redis:6379/0"
    # уже содержит учётные данные — не трогаем
    assert inj("redis://u:p@redis:6379/0", "x") == "redis://u:p@redis:6379/0"
    # не-redis схема — не наше
    assert inj("http://redis:6379/0", "x") == "http://redis:6379/0"
    # rediss (TLS) — тоже redis-семейство
    assert inj("rediss://redis:6379/0", "pw") == "rediss://:pw@redis:6379/0"


def test_redis_url_with_auth_property():
    """Settings.redis_url_with_auth — единая точка для клиентов приложения."""
    st = Settings(REDIS_URL="redis://redis:6379/0", REDIS_PASSWORD="pw", ENVIRONMENT="development")
    assert st.redis_url_with_auth == "redis://:pw@redis:6379/0"
    st2 = Settings(REDIS_URL="redis://redis:6379/0", REDIS_PASSWORD="", ENVIRONMENT="development")
    assert st2.redis_url_with_auth == "redis://redis:6379/0"


def test_development_gate_is_noop():
    """В dev кука без Secure — норма (localhost по http): гейт не срабатывает."""
    assert Settings(ENVIRONMENT="development").COOKIE_SECURE is False
    ensure_production_security(Settings(ENVIRONMENT="development"))


def test_dev_cookie_secure_false_by_default():
    assert Settings(ENVIRONMENT="development").COOKIE_SECURE is False


def test_main_py_calls_production_gate():
    """Страховка от потери вызова при рефакторинге: main.py обязан вызывать
    ensure_production_security() на module level — это единственная точка,
    где небезопасный прод отказывается стартовать."""
    source = MAIN_PY.read_text(encoding="utf-8")
    assert "ensure_production_security" in source
    assert "ensure_production_security()" in source  # вызов, не только импорт
